# 职责：通知守护的**纯逻辑单测** —— 不需要 GTK、不需要 X、不需要 session bus、
#       不需要 Linux。macOS 上 `python3 -m unittest` 直接跑。
#       覆盖：replaces_id 语义、历史容量淘汰方向、去重、限流、expire_timeout 三态、
#             DND/全屏/锁屏、持久化往返与损坏文件、markup 白名单与截断、
#             队列（4 条可见 / 50 条上限 / 顶上来的顺序）、
#             通知窗口位置计算（右上角堆叠 + 边界钳制）、
#             org.freedesktop.Notifications 内省 XML 的静态断言。
# 契约：docs/design/ming-desktop-dbus-api.md §6（§6.1 方法表 / §6.2 行为细则 /
#       §6.3 hints / §6.4 DND·全屏·锁屏）
#       docs/design/ming-desktop-config-schema.md §1.7 notifications.*
# 状态：M3 第 5 步（通知守护）
# 负责人：ming-shell（桌面外壳）
#
# 跑法：
#   python3 -m unittest discover -s desktop/shell/tests -p 'test_*.py' -v
import json
import os
import sys
import tempfile
import unittest

_HERE = os.path.dirname(os.path.abspath(__file__))
_PKG_ROOT = os.path.dirname(_HERE)          # desktop/shell
if _PKG_ROOT not in sys.path:
    sys.path.insert(0, _PKG_ROOT)

from ming_shell import notify_contract as contract      # noqa: E402
from ming_shell import notify_model as nm               # noqa: E402


def make_model(**kwargs):
    """建一个**关掉限流干扰**的模型（除非测试自己关心限流）。"""
    kwargs.setdefault("rate_limit", 10 ** 6)
    kwargs.setdefault("dedup_window_s", 0)
    return nm.NotificationModel(**kwargs)


def post(model, app="测试应用", summary="标题", body="正文", replaces=0,
         timeout=-1, hints=None, actions=(), now=1000.0, icon=""):
    return model.notify(app, replaces, icon, summary, body, actions,
                        hints or {}, timeout, now=now)


# ---------------------------------------------------------------------------
# ① replaces_id 语义（契约 §6.2）
# ---------------------------------------------------------------------------
class ReplacesIdTest(unittest.TestCase):
    def test_replaces_existing_id_updates_in_place(self):
        """同 id 替换：不新增通知、不新增历史条目、id 不变、计数 +1。"""
        model = make_model()
        first = post(model, summary="下载中", body="10%", now=1000.0)
        self.assertTrue(first.show)
        self.assertEqual(first.id, 1)

        second = post(model, summary="下载中", body="50%", replaces=first.id,
                      now=1001.0)
        self.assertEqual(second.id, first.id, "替换必须返回同一个 id")
        self.assertEqual(len(model.history), 1, "替换不得新增历史条目")
        self.assertEqual(model.get(first.id).body, "50%")
        self.assertEqual(model.get(first.id).count, 2)
        self.assertEqual(model.get(first.id).created_at, 1000.0,
                         "created_at 应保持首次创建时间")

    def test_replaces_existing_does_not_replay_entrance(self):
        """已在屏幕上：只更新内容（update=True），不重新显示（show=False）。"""
        model = make_model()
        first = post(model, now=1000.0)
        second = post(model, body="新正文", replaces=first.id, now=1001.0)
        self.assertFalse(second.show, "同 id 替换不得重播入场动画")
        self.assertTrue(second.update)
        self.assertEqual(second.reason, nm.REASON_REPLACED)
        self.assertEqual(len(model.active), 1)

    def test_different_id_is_a_new_notification(self):
        """不同 id：新增一条，历史 +1。"""
        model = make_model()
        first = post(model, summary="A", now=1000.0)
        second = post(model, summary="B", now=1001.0)
        self.assertNotEqual(second.id, first.id)
        self.assertEqual(len(model.history), 2)

    def test_replaces_nonexistent_id_becomes_new(self):
        """非 0 但不存在 → 当新通知处理，返回**新** id（契约 §6.2）。"""
        model = make_model()
        decision = post(model, summary="幽灵替换", replaces=999, now=1000.0)
        self.assertTrue(decision.show)
        self.assertNotEqual(decision.id, 999)
        self.assertEqual(len(model.history), 1)

    def test_replaces_resets_timeout_timer(self):
        """替换要**重置超时计时**（契约 §6.2）。"""
        model = make_model()
        first = post(model, timeout=5000, now=1000.0)
        post(model, replaces=first.id, timeout=5000, now=1004.0)
        item = model.get(first.id)
        self.assertEqual(item.expires_at(), 1009.0,
                         "expires_at 必须从 updated_at 重算")

    def test_replaces_closed_notification_shows_again(self):
        """替换一条已关闭的通知：重新显示，id 不变。"""
        model = make_model()
        first = post(model, now=1000.0)
        model.close(first.id, now=1001.0)
        self.assertEqual(len(model.active), 0)
        again = post(model, replaces=first.id, now=1002.0)
        self.assertEqual(again.id, first.id)
        self.assertTrue(again.show)
        self.assertEqual(len(model.history), 1)


# ---------------------------------------------------------------------------
# ② 历史容量（契约 §6.2：历史 200 条上限，超出丢最旧）
# ---------------------------------------------------------------------------
class HistoryCapacityTest(unittest.TestCase):
    def test_history_evicts_oldest_when_over_capacity(self):
        model = make_model(history_size=10)
        ids = [post(model, summary="第%d条" % i, now=1000.0 + i).id
               for i in range(12)]
        self.assertEqual(len(model.history), 10)
        summaries = [item.summary for item in model.history]
        self.assertNotIn("第0条", summaries, "最旧的必须被淘汰")
        self.assertNotIn("第1条", summaries)
        self.assertIn("第11条", summaries, "最新的必须还在")
        self.assertIsNone(model.get(ids[0]), "被淘汰的 id 不应再能查到")

    def test_history_size_is_clamped_to_contract_bounds(self):
        """§1.7：history_size 范围 10–200，越界钳制。"""
        self.assertEqual(make_model(history_size=1).history_size, 10)
        self.assertEqual(make_model(history_size=9999).history_size, 200)

    def test_evicted_active_notification_is_reported_for_signal(self):
        """被容量淘汰且**仍在屏幕上**的通知，必须报出来（好发 NotificationClosed）。"""
        model = make_model(history_size=10, max_visible=4)
        first = post(model, summary="会被挤掉的", now=1000.0)
        evicted = []
        for index in range(10):
            decision = post(model, summary="填充%d" % index, now=1001.0 + index)
            evicted.extend(decision.evicted)
        self.assertIn((first.id, contract.REASON_REPLACED), evicted)


# ---------------------------------------------------------------------------
# ③ 降噪：去重（同 app + 同 summary + 同 body 在时间窗内合并）
# ---------------------------------------------------------------------------
class DedupTest(unittest.TestCase):
    def test_identical_notification_within_window_merges(self):
        model = nm.NotificationModel(dedup_window_s=10.0, rate_limit=10 ** 6)
        first = post(model, app="更新", summary="有可用更新", body="26.5.1",
                     now=1000.0)
        second = post(model, app="更新", summary="有可用更新", body="26.5.1",
                      now=1005.0)
        self.assertEqual(second.id, first.id, "窗口内必须合并成同一条")
        self.assertEqual(second.reason, nm.REASON_MERGED)
        self.assertEqual(len(model.history), 1)
        self.assertEqual(model.get(first.id).count, 2)

    def test_identical_notification_outside_window_is_new(self):
        model = nm.NotificationModel(dedup_window_s=10.0, rate_limit=10 ** 6)
        first = post(model, summary="有可用更新", body="26.5.1", now=1000.0)
        second = post(model, summary="有可用更新", body="26.5.1", now=1020.0)
        self.assertNotEqual(second.id, first.id, "窗口外不得合并")
        self.assertEqual(len(model.history), 2)

    def test_different_app_not_deduplicated(self):
        model = nm.NotificationModel(dedup_window_s=10.0, rate_limit=10 ** 6)
        first = post(model, app="应用甲", summary="同一句话", body="同一段",
                     now=1000.0)
        second = post(model, app="应用乙", summary="同一句话", body="同一段",
                      now=1001.0)
        self.assertNotEqual(second.id, first.id)
        self.assertEqual(len(model.history), 2)

    def test_different_body_not_deduplicated(self):
        model = nm.NotificationModel(dedup_window_s=10.0, rate_limit=10 ** 6)
        first = post(model, summary="进度", body="10%", now=1000.0)
        second = post(model, summary="进度", body="20%", now=1001.0)
        self.assertNotEqual(second.id, first.id)

    def test_closed_notification_is_not_revived_by_dedup(self):
        """用户已经关掉的那条不该被后来的重复通知"复活"。"""
        model = nm.NotificationModel(dedup_window_s=10.0, rate_limit=10 ** 6)
        first = post(model, summary="提醒", body="喝水", now=1000.0)
        model.dismiss(first.id, now=1001.0)
        second = post(model, summary="提醒", body="喝水", now=1002.0)
        self.assertNotEqual(second.id, first.id)
        self.assertTrue(second.show, "关闭后的重复通知应重新弹")


# ---------------------------------------------------------------------------
# ④ 降噪：限流（同 app 在窗口内超过 N 条 → 合并到最近一条）
# ---------------------------------------------------------------------------
class RateLimitTest(unittest.TestCase):
    def test_rate_limit_merges_beyond_threshold(self):
        model = nm.NotificationModel(dedup_window_s=0, rate_limit=3,
                                     rate_window_s=60.0)
        ids = [post(model, app="刷屏应用", summary="第%d条" % i,
                    now=1000.0 + i).id for i in range(3)]
        self.assertEqual(len(set(ids)), 3, "前 3 条应各自独立")

        overflow = post(model, app="刷屏应用", summary="第3条", now=1004.0)
        self.assertEqual(overflow.reason, nm.REASON_RATE_LIMITED)
        self.assertEqual(overflow.id, ids[-1], "超限必须合并到最近一条")
        self.assertEqual(len(model.history), 3)

    def test_rate_limit_is_per_app(self):
        model = nm.NotificationModel(dedup_window_s=0, rate_limit=2,
                                     rate_window_s=60.0)
        for index in range(2):
            post(model, app="应用甲", summary="甲%d" % index, now=1000.0 + index)
        decision = post(model, app="应用乙", summary="乙0", now=1003.0)
        self.assertEqual(decision.reason, nm.REASON_NEW,
                         "限流不得跨应用累计")

    def test_rate_limit_window_expires(self):
        model = nm.NotificationModel(dedup_window_s=0, rate_limit=2,
                                     rate_window_s=60.0)
        post(model, app="应用", summary="甲", now=1000.0)
        post(model, app="应用", summary="乙", now=1001.0)
        later = post(model, app="应用", summary="丙", now=1100.0)
        self.assertEqual(later.reason, nm.REASON_NEW,
                         "窗口过后应恢复为独立通知")


# ---------------------------------------------------------------------------
# ⑤ expire_timeout 三态（契约 §6.2 / §6.3）
# ---------------------------------------------------------------------------
class ExpireTimeoutTest(unittest.TestCase):
    def test_minus_one_uses_server_default(self):
        self.assertEqual(nm.compute_timeout(-1), nm.DEFAULT_TIMEOUT_MS)
        self.assertEqual(nm.compute_timeout(-1), 5000)
        self.assertEqual(nm.compute_timeout(-42), 5000, "任何负数都按默认")

    def test_zero_with_normal_urgency_falls_back_to_default(self):
        """0 = 永不超时，但**仅当 critical**；normal 下按默认（契约 §6.2）。"""
        self.assertEqual(nm.compute_timeout(0, nm.URGENCY_NORMAL), 5000)

    def test_zero_with_critical_never_expires(self):
        self.assertEqual(nm.compute_timeout(0, nm.URGENCY_CRITICAL), 0)

    def test_positive_is_clamped_to_60_seconds(self):
        self.assertEqual(nm.compute_timeout(3000), 3000)
        self.assertEqual(nm.compute_timeout(120000), 60000, "上限 60000 ms")
        self.assertEqual(nm.compute_timeout(1), 1)

    def test_critical_never_auto_expires(self):
        """critical 永不自动超时（契约 §6.3），即使传了正数。"""
        self.assertEqual(nm.compute_timeout(3000, nm.URGENCY_CRITICAL), 0)

    def test_timeout_is_stored_and_expiry_computed(self):
        model = make_model()
        decision = post(model, timeout=3000, now=1000.0)
        item = model.get(decision.id)
        self.assertEqual(item.timeout_ms, 3000)
        self.assertEqual(item.expires_at(), 1003.0)

    def test_expire_due_closes_only_expired(self):
        model = make_model()
        short = post(model, summary="短", timeout=1000, now=1000.0)
        long_ = post(model, summary="长", timeout=30000, now=1000.0)
        expired = model.expire_due(now=1002.0)
        self.assertEqual(expired, [(short.id, contract.REASON_EXPIRED)])
        # 关闭后条目仍在 _by_id 里（通知中心要能查到"已过期"这条），state 变 closed
        self.assertEqual(model.get(short.id).state, nm.STATE_CLOSED)
        self.assertEqual(model.get(short.id).closed_reason,
                         contract.REASON_EXPIRED)
        self.assertNotIn(short.id, model.active, "过期后不得再占屏幕槽位")
        self.assertEqual(model.get(long_.id).state, nm.STATE_ACTIVE)

    def test_never_expiring_notification_survives(self):
        model = make_model()
        decision = post(model, timeout=0, hints={"urgency": 2}, now=1000.0)
        self.assertEqual(model.get(decision.id).timeout_ms, 0)
        self.assertEqual(model.expire_due(now=10 ** 9), [])
        self.assertEqual(model.get(decision.id).state, nm.STATE_ACTIVE)


# ---------------------------------------------------------------------------
# ⑥ DND / 全屏 / 锁屏（契约 §6.4）
# ---------------------------------------------------------------------------
class DndTest(unittest.TestCase):
    def test_dnd_keeps_history_but_hides_bubble(self):
        """DND 开启：不弹窗，但**仍入历史**（契约 §6.4）。"""
        model = make_model(dnd=True)
        decision = post(model, summary="静默通知", now=1000.0)
        self.assertFalse(decision.show)
        self.assertEqual(decision.reason, nm.REASON_DND)
        self.assertGreater(decision.id, 0, "仍应分配 id 并入历史")
        self.assertEqual(len(model.history), 1)
        self.assertEqual(len(model.active), 0)

    def test_dnd_still_shows_critical(self):
        """critical 是安全例外：DND 下仍然显示。"""
        model = make_model(dnd=True)
        decision = post(model, summary="严重错误", hints={"urgency": 2},
                        now=1000.0)
        self.assertTrue(decision.show)
        self.assertEqual(len(model.active), 1)

    def test_dnd_off_shows_normally(self):
        model = make_model(dnd=False)
        self.assertTrue(post(model, now=1000.0).show)

    def test_locked_hides_even_critical(self):
        """锁屏后连 critical 也不显示（隐私，契约 §6.4）。"""
        model = make_model(locked=True)
        normal = post(model, summary="普通", now=1000.0)
        critical = post(model, summary="严重", hints={"urgency": 2}, now=1001.0)
        self.assertFalse(normal.show)
        self.assertEqual(normal.reason, nm.REASON_LOCKED)
        self.assertFalse(critical.show, "锁屏下 critical 也不得显示")
        self.assertEqual(critical.reason, nm.REASON_LOCKED)
        self.assertEqual(len(model.history), 2, "锁屏时仍入历史")

    def test_fullscreen_hides_normal_but_shows_critical(self):
        model = make_model(fullscreen=True)
        normal = post(model, summary="普通", now=1000.0)
        critical = post(model, summary="严重", hints={"urgency": 2}, now=1001.0)
        self.assertEqual(normal.reason, nm.REASON_FULLSCREEN)
        self.assertTrue(critical.show)

    def test_scheduled_dnd_window(self):
        """定时免打扰：22:00-07:00 跨零点。"""
        window = nm.parse_schedule_window("22:00-07:00")
        self.assertEqual(window, (22 * 60, 7 * 60))
        self.assertTrue(nm.in_schedule_window(23 * 60, window))
        self.assertTrue(nm.in_schedule_window(3 * 60, window))
        self.assertFalse(nm.in_schedule_window(12 * 60, window))
        self.assertFalse(nm.in_schedule_window(7 * 60, window))

    def test_invalid_schedule_is_ignored(self):
        self.assertIsNone(nm.parse_schedule_window("不是时间"))
        self.assertIsNone(nm.parse_schedule_window("25:00-07:00"))
        self.assertFalse(nm.dnd_active(False, ["垃圾", "", None]))


# ---------------------------------------------------------------------------
# ⑦ 队列（契约 §6.2：最多 4 条可见 / 队列 50 条 / 超出丢最旧）
# ---------------------------------------------------------------------------
class QueueTest(unittest.TestCase):
    def test_fifth_notification_is_queued(self):
        model = make_model(max_visible=4)
        decisions = [post(model, summary="第%d条" % i, now=1000.0 + i)
                     for i in range(5)]
        self.assertTrue(all(d.show for d in decisions[:4]))
        self.assertFalse(decisions[4].show)
        self.assertEqual(decisions[4].reason, nm.REASON_QUEUED)
        self.assertEqual(len(model.active), 4)
        self.assertEqual(len(model.queue), 1)

    def test_closing_active_promotes_queued(self):
        model = make_model(max_visible=2)
        first = post(model, summary="甲", now=1000.0)
        post(model, summary="乙", now=1001.0)
        third = post(model, summary="丙", now=1002.0)
        result = model.close(first.id, now=1003.0)
        self.assertTrue(result.closed)
        self.assertEqual(result.promoted, (third.id,),
                         "关掉一条后队列里的必须顶上来")
        self.assertEqual(len(model.active), 2)

    def test_queue_limit_evicts_oldest(self):
        model = make_model(max_visible=1, queue_limit=2)
        post(model, summary="显示中", now=1000.0)
        queued = [post(model, summary="排队%d" % i, now=1001.0 + i)
                  for i in range(4)]
        self.assertEqual(len(model.queue), 2)
        self.assertNotIn(queued[0].id, model.queue, "最旧的排队项必须被丢")
        self.assertIn(queued[3].id, model.queue)

    def test_close_unknown_id_is_silent_success(self):
        """契约 §6.1：不存在时静默成功，不报错。"""
        model = make_model()
        result = model.close(4242)
        self.assertFalse(result.closed)
        self.assertIsNone(result.reason)


# ---------------------------------------------------------------------------
# ⑧ 文本处理（契约 §6.2：markup 白名单 + 2000 字节截断）
# ---------------------------------------------------------------------------
class SanitizeTest(unittest.TestCase):
    def test_script_tag_is_stripped(self):
        cleaned, _ = nm.sanitize_markup('正常<script>alert("x")</script>文本')
        self.assertNotIn("<script", cleaned)
        self.assertIn("正常", cleaned)
        self.assertIn("文本", cleaned)

    def test_allowed_tags_survive(self):
        cleaned, _ = nm.sanitize_markup("<b>粗</b><i>斜</i><u>线</u>"
                                        '<span weight="bold">色</span>')
        self.assertIn("<b>粗</b>", cleaned)
        self.assertIn("<i>斜</i>", cleaned)
        self.assertIn("<u>线</u>", cleaned)
        self.assertIn("<span", cleaned)

    def test_javascript_href_is_neutralised(self):
        cleaned, _ = nm.sanitize_markup('<a href="javascript:evil()">点我</a>')
        self.assertNotIn("javascript:", cleaned)
        self.assertIn("点我", cleaned)

    def test_http_href_is_kept(self):
        cleaned, _ = nm.sanitize_markup('<a href="https://ming.os">看这里</a>')
        self.assertIn('href="https://ming.os"', cleaned)

    def test_body_is_truncated_to_2000_bytes(self):
        cleaned, truncated = nm.sanitize_markup("汉" * 2000)
        self.assertTrue(truncated)
        self.assertLessEqual(len(cleaned.encode("utf-8")), 2000)
        cleaned.encode("utf-8").decode("utf-8")     # 不得切坏 UTF-8

    def test_empty_summary_drops_notification(self):
        model = make_model()
        decision = post(model, summary="   ", now=1000.0)
        self.assertEqual(decision.id, 0, "summary 为空必须返回 id=0")
        self.assertEqual(len(model.history), 0)


# ---------------------------------------------------------------------------
# ⑨ hints 解析（契约 §6.3）
# ---------------------------------------------------------------------------
class HintsTest(unittest.TestCase):
    def test_urgency_accepts_byte_and_int(self):
        self.assertEqual(nm.parse_hints({"urgency": 2})["urgency"], 2)
        self.assertEqual(nm.parse_hints({"urgency": b"\x00"})["urgency"], 0)
        self.assertEqual(nm.parse_hints({"urgency": 9})["urgency"], 2,
                         "越界应钳制到 2")

    def test_unknown_hint_is_ignored_not_error(self):
        parsed = nm.parse_hints({"完全未知": "值", "urgency": 1})
        self.assertEqual(parsed["urgency"], 1)
        self.assertIn("完全未知", parsed["extras"])

    def test_oversized_image_data_is_ignored(self):
        huge = (1024, 1024, 0, False, 8, 4, b"\x00" * 1024)
        self.assertIsNone(nm.parse_hints({"image-data": huge})["image_data"])
        small = (16, 16, 64, False, 8, 4, b"\x00" * 1024)
        self.assertIsNotNone(nm.parse_hints({"image_data": small})["image_data"])

    def test_transient_notification_skips_history(self):
        """契约 §6.3：transient=true 时不进历史。"""
        model = make_model()
        decision = post(model, hints={"transient": True}, now=1000.0)
        self.assertTrue(decision.show)
        self.assertEqual(len(model.history), 0)
        self.assertEqual(len(model.active), 1)

    def test_blocked_app_is_dropped(self):
        """notifications.blocked_apps：完全屏蔽。"""
        model = make_model(blocked_apps=["烦人应用"])
        self.assertEqual(post(model, app="烦人应用").id, 0)
        self.assertEqual(len(model.history), 0)

    def test_empty_app_name_becomes_system(self):
        model = make_model()
        decision = post(model, app="", now=1000.0)
        self.assertEqual(model.get(decision.id).app_name, "系统")


# ---------------------------------------------------------------------------
# ⑩ 持久化往返（契约 §6.2：~/.local/state/ming/notifications.jsonl）
# ---------------------------------------------------------------------------
class PersistenceTest(unittest.TestCase):
    def test_roundtrip_preserves_content(self):
        model = make_model()
        post(model, app="甲", summary="第一条", body="正文一", now=1000.0)
        post(model, app="乙", summary="第二条", body="正文二", now=1001.0)
        # 恢复后一律是 closed（重启不再弹），所以基线也用"全 closed"来比。
        model.close(model.history[0].id, now=1002.0)
        model.close(model.history[1].id, now=1003.0)
        text = model.serialize()

        restored = make_model()
        count = restored.deserialize(text)
        self.assertEqual(count, 2)
        self.assertEqual(len(restored.history), 2)
        self.assertEqual([i.summary for i in restored.history],
                         ["第一条", "第二条"])
        self.assertEqual([i.app_name for i in restored.history], ["甲", "乙"])
        self.assertEqual(restored.history[0].body, "正文一")
        self.assertEqual(restored.serialize(), text, "序列化必须幂等")

    def test_restored_notifications_are_closed_and_not_reshown(self):
        """重启后不该再弹一遍，但历史内容还在。"""
        model = make_model()
        post(model, summary="旧通知", now=1000.0)
        restored = make_model()
        restored.deserialize(model.serialize())
        self.assertEqual(len(restored.active), 0, "恢复的通知不得自动显示")
        self.assertEqual(restored.history[0].state, nm.STATE_CLOSED)

    def test_id_counter_continues_after_restore(self):
        model = make_model()
        post(model, now=1000.0)
        post(model, now=1001.0)
        restored = make_model()
        restored.deserialize(model.serialize())
        decision = restored.notify("应用", 0, "", "新的一条", "", (), {}, -1,
                                   now=1002.0)
        self.assertGreater(decision.id, 2, "新 id 不得与恢复的撞号")

    def test_corrupt_file_gives_empty_history_without_crash(self):
        """损坏的持久化文件 → 空历史启动且不崩（验收要求）。"""
        for garbage in ("{不是 json", "not json at all\n\x00\x01",
                        '{"id": 1}\n{"坏行"\n', ""):
            model = make_model()
            count = model.deserialize(garbage)
            self.assertGreaterEqual(count, 0)
            self.assertEqual(len(model.history), 0 if "id" not in garbage else 0)

    def test_partial_line_kept_others_dropped(self):
        good = json.dumps({"id": 7, "summary": "好的一条", "app_name": "应用",
                           "body": "正文", "urgency": 1, "updated_at": 1000.0})
        model = make_model()
        count = model.deserialize(good + "\n{截断的坏行\n")
        self.assertEqual(count, 1)
        self.assertEqual(model.history[0].summary, "好的一条")

    def test_save_and_load_on_disk(self):
        with tempfile.TemporaryDirectory() as directory:
            path = os.path.join(directory, "notifications.jsonl")
            model = make_model()
            post(model, summary="落盘测试", body="正文", now=1000.0)
            ok, detail = model.save(path)
            self.assertTrue(ok, detail)
            self.assertEqual(os.stat(path).st_mode & 0o777, 0o600,
                             "历史文件必须是 0600（契约 §1 权限表）")

            restored = make_model()
            count, detail = restored.load(path)
            self.assertEqual(count, 1, detail)
            self.assertEqual(restored.history[0].summary, "落盘测试")

    def test_missing_file_is_not_an_error(self):
        with tempfile.TemporaryDirectory() as directory:
            model = make_model()
            count, detail = model.load(os.path.join(directory, "nope.jsonl"))
            self.assertEqual(count, 0)
            self.assertIn("cannot read", detail)
            self.assertEqual(len(model.history), 0)


# ---------------------------------------------------------------------------
# ⑪ 分组（通知中心按应用分组）
# ---------------------------------------------------------------------------
class GroupingTest(unittest.TestCase):
    def test_grouped_by_app_most_recent_first(self):
        model = make_model()
        post(model, app="甲", summary="甲1", now=1000.0)
        post(model, app="乙", summary="乙1", now=1001.0)
        post(model, app="甲", summary="甲2", now=1002.0)
        groups = model.grouped_by_app()
        self.assertEqual(list(groups), ["甲", "乙"], "组间按最新时间倒序")
        self.assertEqual([i.summary for i in groups["甲"]], ["甲2", "甲1"],
                         "组内最近在前")

    def test_app_exit_clears_after_grace(self):
        """契约 §6.4：应用退出后 60 s 自动清除。"""
        model = make_model()
        decision = post(model, app="已退出的应用", now=1000.0)
        self.assertEqual(model.expire_for_app("已退出的应用", now=1030.0), [])
        removed = model.expire_for_app("已退出的应用", now=1061.0)
        self.assertEqual(removed, [decision.id])


# ---------------------------------------------------------------------------
# ⑫ 位置计算（契约 §6.2 右上角堆叠；26.4.x notify-location=3）
# ---------------------------------------------------------------------------
class LayoutTest(unittest.TestCase):
    def test_top_right_first_position(self):
        positions = nm.layout_positions(
            1, 1280, 800, width=360, margin=12, top_offset=32, item_height=88)
        self.assertEqual(positions, [(908, 44)],
                         "右上角：x = 1280-360-12，y = 32+12")

    def test_stack_grows_downwards(self):
        positions = nm.layout_positions(
            3, 1280, 800, width=360, margin=12, top_offset=32,
            item_height=88, gap=8)
        self.assertEqual(positions[0], (908, 44))
        self.assertEqual(positions[1], (908, 140))
        self.assertEqual(positions[2], (908, 236))
        ys = [y for _x, y in positions]
        self.assertEqual(ys, sorted(ys), "必须自上而下单调递增")

    def test_never_overlaps_topbar(self):
        """通知不得盖住顶栏（top_offset = 顶栏高度）。"""
        for count in range(1, 5):
            positions = nm.layout_positions(
                count, 1280, 800, top_offset=32, margin=12)
            self.assertTrue(all(y >= 44 for _x, y in positions))

    def test_clamped_inside_screen_when_too_many(self):
        """超过屏幕高度时必须被钳制在屏内，不得飞到屏幕外。"""
        positions = nm.layout_positions(
            20, 1280, 400, width=360, item_height=88, gap=8, margin=12,
            top_offset=32)
        bottom_limit = 400 - 12 - 88
        self.assertTrue(all(0 <= y <= bottom_limit for _x, y in positions),
                        "所有 y 必须落在 [44, %d]" % bottom_limit)
        self.assertTrue(all(0 <= x <= 1280 - 360 for x, _y in positions))

    def test_bottom_right_anchor_stacks_upwards(self):
        positions = nm.layout_positions(
            2, 1280, 800, anchor="bottom-right", width=360, margin=12,
            item_height=88, gap=8)
        self.assertEqual(positions[0][1], 800 - 12 - 88, "第 0 个在最下")
        self.assertLess(positions[1][1], positions[0][1], "第 1 个在它上方")

    def test_top_center_anchor(self):
        positions = nm.layout_positions(
            1, 1280, 800, anchor="top-center", width=360, margin=12)
        self.assertEqual(positions[0][0], (1280 - 360) // 2)

    def test_narrow_screen_does_not_overflow(self):
        """屏比气泡还窄：钉在左边距，不出现负 x。"""
        positions = nm.layout_positions(1, 320, 200, width=360, margin=12)
        self.assertGreaterEqual(positions[0][0], 12)
        self.assertGreaterEqual(positions[0][1], 0)

    def test_zero_count_returns_empty(self):
        self.assertEqual(nm.layout_positions(0, 1280, 800), [])
        self.assertEqual(nm.layout_positions(-3, 1280, 800), [])
        self.assertEqual(nm.layout_positions("坏值", 1280, 800), [])

    def test_multi_monitor_offset_applied(self):
        """多显示器：坐标要带上主显示器的原点偏移。"""
        positions = nm.layout_positions(1, 1920, 1080, screen_x=1280, screen_y=0,
                                        width=360, margin=12, top_offset=32)
        self.assertEqual(positions[0][0], 1280 + 1920 - 360 - 12)

    def test_visible_slots(self):
        self.assertEqual(nm.visible_slots(4, 0), 4)
        self.assertEqual(nm.visible_slots(4, 3), 1)
        self.assertEqual(nm.visible_slots(4, 4), 0)


# ---------------------------------------------------------------------------
# ⑬ D-Bus 契约的静态断言（验收③：不依赖真 session bus）
# ---------------------------------------------------------------------------
class IntrospectionTest(unittest.TestCase):
    def test_introspection_matches_contract_tables(self):
        ok, problems = contract.validate_introspection()
        self.assertTrue(ok, "内省 XML 与契约表不一致：%s" % problems)

    def test_exactly_four_methods(self):
        parsed = contract.parse_introspection()
        methods = parsed[contract.INTERFACE]["methods"]
        self.assertEqual(sorted(methods),
                         ["CloseNotification", "GetCapabilities",
                          "GetServerInformation", "Notify"])
        self.assertEqual(len(methods), 4)

    def test_notify_signature_is_eight_in_one_out(self):
        """Notify: susssasa{sv}i → u（8 个入参、1 个出参 u）。"""
        parsed = contract.parse_introspection()
        notify = parsed[contract.INTERFACE]["methods"]["Notify"]
        self.assertEqual(contract.signature_of(notify["in"]), "susssasa{sv}i")
        self.assertEqual(len(notify["in"]), 8, "必须恰好 8 个入参")
        self.assertEqual([name for name, _t in notify["in"]],
                         ["app_name", "replaces_id", "app_icon", "summary",
                          "body", "actions", "hints", "expire_timeout"])
        self.assertEqual(notify["out"], [("id", "u")])

    def test_exactly_two_signals_with_contract_payloads(self):
        parsed = contract.parse_introspection()
        signals = parsed[contract.INTERFACE]["signals"]
        self.assertEqual(sorted(signals), ["ActionInvoked", "NotificationClosed"])
        self.assertEqual(contract.signature_of(signals["NotificationClosed"]),
                         "uu")
        self.assertEqual(contract.signature_of(signals["ActionInvoked"]), "us")

    def test_capabilities_per_contract(self):
        caps = contract.capabilities()
        for required in ("body", "body-markup", "body-hyperlinks",
                         "icon-static", "actions", "persistence", "sound"):
            self.assertIn(required, caps)
        self.assertNotIn("icon-multi", caps, "契约 §6.1 明确不得返回 icon-multi")

    def test_server_information_per_contract(self):
        self.assertEqual(contract.server_information(),
                         ("ming-shell", "Ming OS", "26.5.0", "1.2"))

    def test_reason_codes_match_contract(self):
        self.assertEqual(contract.REASON_EXPIRED, 1)
        self.assertEqual(contract.REASON_DISMISSED, 2)
        self.assertEqual(contract.REASON_CLOSED_BY_CALL, 3)
        self.assertEqual(contract.REASON_REPLACED, 4)
        # notify_model 内部复制的常量必须与契约层一致（防两处漂移）
        self.assertEqual(nm._CLOSE_EXPIRED, contract.REASON_EXPIRED)
        self.assertEqual(nm._CLOSE_DISMISSED, contract.REASON_DISMISSED)
        self.assertEqual(nm._CLOSE_BY_CALL, contract.REASON_CLOSED_BY_CALL)
        self.assertEqual(nm._CLOSE_REPLACED, contract.REASON_REPLACED)

    def test_bus_name_and_object_path(self):
        self.assertEqual(contract.BUS_NAME, "org.freedesktop.Notifications")
        self.assertEqual(contract.OBJECT_PATH, "/org/freedesktop/Notifications")
        self.assertEqual(contract.INTERFACE, "org.freedesktop.Notifications")

    def test_introspection_xml_is_wellformed(self):
        import xml.etree.ElementTree as ET
        root = ET.fromstring(contract.INTROSPECTION_XML)
        self.assertEqual(root.tag, "node")
        self.assertIsNotNone(root.find("interface"))


# ---------------------------------------------------------------------------
# ⑭ 模型配置热更新（Settings1 接进来时用）
# ---------------------------------------------------------------------------
class ConfigureTest(unittest.TestCase):
    def test_configure_updates_known_keys_only(self):
        model = make_model()
        model.configure(dnd=True, history_size=50, 不认识的键=123,
                        default_timeout_ms=8000)
        self.assertTrue(model.dnd)
        self.assertEqual(model.history_size, 50)
        self.assertEqual(model.default_timeout_ms, 8000)

    def test_configure_ignores_bad_values(self):
        model = make_model()
        model.configure(history_size="不是数字", default_timeout_ms=None)
        self.assertEqual(model.history_size, nm.DEFAULT_HISTORY_SIZE)
        self.assertEqual(model.default_timeout_ms, nm.DEFAULT_TIMEOUT_MS)


if __name__ == "__main__":
    unittest.main(verbosity=2)
