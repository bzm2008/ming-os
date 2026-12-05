# Ming OS｜Papyrus 与若蘅浏览器

44 秒中文产品预览。1920×1080，24 帧每秒，配乐与画面内中文文案。使用 Remotion 4.0.548 渲染。

## 重新编辑或渲染

本目录仅保存工程源码。将已交付的「Ming OS｜双应用宣传片工程.zip」中的 `public/` 解压到本目录后再渲染；Git 不保存实录、配乐、第三方运行库或生成成片。素材均是已交付短片的输入，项目可离线使用已有素材。

1. 在此目录运行 `npm ci`。
2. 可选：`npx --yes @remotion/cli@4.0.548 studio src/index.jsx`。
3. 运行 `node render.mjs`。需要指定已安装的 Chromium/Chrome 时运行 `CHROMIUM=/absolute/path/to/chrome node render.mjs`。主片输出至 `out/`。
4. `node render.mjs --stills` 导出抽帧。镜头顺序、片长、剪辑时间在 `src/index.jsx`；配色和字号在 `src/theme.css`；剪辑素材在 `public/`。

## 动效技能

云端通过 Codex Skill Installer 将上游技能安装在工程的 `.agents/skills`，未覆盖个人全局技能。迁移时可从官方仓库安装：
- [Remotion Agent Skills](https://github.com/remotion-dev/skills)（`skills/remotion-best-practices` 等）
- [Diffusion Studio Text to Lottie](https://github.com/diffusionstudio/lottie)（`skills/text-to-lottie`）
- [LottieFiles Motion Design](https://github.com/LottieFiles/motion-design-skill)（`skills/motion-design`）

影片按镜头时序用 Remotion 控制节奏；动效使用 React、SVG 和 CSS，不依赖 Lottie 运行库。片头采用少量装饰动画，产品段落优先保留界面可读性。

## 画面来源和口径

- Papyrus 首页、表格及设计工作台为此前的预览版录屏。
- Word、PPT、PDF 为实际运行的办公引擎录屏；AI 改写、插入文字框及添加 PDF 批注为此前用本地测试模型实测。没有把测试模型画面当作 Scallion 线上账号验收。
- 若蘅部分使用实际 Firefox ESR 测试截图，片中对指示圈和画面做了动效，不是浏览器操作录屏或性能报告。不承诺 4 GB 真机指标，不宣称已正式上线。
- 配乐为此前 Papyrus 宣传片的原配乐，重新剪辑并加淡入淡出。
