import type { CatalogSource, CatalogTrack } from '../music/types';
import type { Track } from '../../types/music';

/** Shapes and limits of the data kept in coco.db, shared with the client. */

/** Name length limit, shared with the platforms' playlist dialogs. */
export const PLAYLIST_NAME_MAX = 40;
/** Same bound as the play queue: keeps a playlist (and the queue it becomes) manageable. */
export const PLAYLIST_TRACK_LIMIT = 2000;
export const QUEUE_LIMIT = 2000;
export const RECENT_PLAYS_LIMIT = 300;

/** Platform playlist or album a 本地歌单 was copied from (导入歌单 / 存为本地歌单). */
export type PlaylistOrigin = { kind: 'playlist' | 'album'; source: CatalogSource; id: string };

/** 本地歌单 without its songs (sidebar, menus). `cover` falls back to the first song with artwork. */
export interface LocalPlaylistSummary {
  id: string;
  name: string;
  description?: string;
  cover?: string;
  origin?: PlaylistOrigin;
  trackCount: number;
  /** Epoch ms. */
  createdAt: number;
  updatedAt: number;
}

/** Entries are player tracks, so one playlist mixes NetEase, QQ and Kugou songs with local files. */
export interface LocalPlaylist extends LocalPlaylistSummary {
  tracks: Track[];
}

/** 最近播放: one entry per song; replaying moves it to the top and bumps the count. */
export type RecentPlay = { track: Track; playedAt: number; count: number };

/** A file of an earlier version that exists but could not be read; kept for the next attempt. */
export type LegacyFileProblem = { file: string; path: string };

/** Saved play queue (restored paused on launch) and where the current song was. */
export type PlayerSnapshot = { queue: Track[]; currentId?: string; position?: { id: string; t: number } };

/* ───────── Listening footprint & annual report ───────── */

export type ListeningSource = CatalogSource | 'local';
export type InsightsRange = '7d' | '30d' | 'year' | 'all';

export interface HeatmapDay {
  /** YYYY-MM-DD in local time. */
  date: string;
  count: number;
  level: 0 | 1 | 2 | 3 | 4;
}

export interface PlatformShare {
  source: ListeningSource;
  label: string;
  count: number;
  share: number;
}

export interface RankedTrack {
  trackId: string;
  title: string;
  artist: string;
  album?: string;
  cover?: string;
  source: ListeningSource;
  count: number;
  firstPlayedAt: number;
  lastPlayedAt: number;
  /** Full Track snapshot when still present in recent_plays, so UI can play directly. */
  track?: Track;
}

export interface RankedArtist {
  name: string;
  count: number;
  songCount: number;
  cover?: string;
}

export interface RankedAlbum {
  name: string;
  artist: string;
  count: number;
  cover?: string;
}

export interface DailyTrendPoint {
  /** YYYY-MM-DD in local time. */
  date: string;
  count: number;
  minutes: number;
}

export interface DurationBucket {
  id: 'short' | 'medium' | 'long' | 'epic';
  label: string;
  count: number;
  share: number;
}

export interface DayPeriodShare {
  id: 'night' | 'morning' | 'afternoon' | 'evening';
  label: string;
  range: string;
  count: number;
  share: number;
}

export interface ListeningSummary {
  range: InsightsRange;
  totalPlays: number;
  uniqueTracks: number;
  uniqueArtists: number;
  uniqueAlbums: number;
  totalMinutes: number;
  activeDays: number;
  streakDays: number;
  longestStreak: number;
  /** Last 26 weeks (182 days) aligned Monday → Sunday. */
  heatmap: HeatmapDay[];
  /** Chronological daily play counts & listening minutes for the trend chart. */
  dailyTrend: DailyTrendPoint[];
  /** 12 months (1..12) play counts and listening minutes. */
  monthly: Array<{ month: number; count: number; minutes: number }>;
  /** 24 buckets for hours 0..23 in local time. */
  hourly: number[];
  /** 4 coarse day-period buckets (凌晨 / 上午 / 下午 / 夜晚). */
  dayPeriods: DayPeriodShare[];
  /** 7 buckets Monday (0) .. Sunday (6). */
  weekday: number[];
  /** Non-zero [hour (0..23), weekday (0=Mon..6=Sun), count] tuples for punch-card scatter. */
  punchCard: Array<[number, number, number]>;
  /** Share of plays occurring on Saturday & Sunday (0..1). */
  weekendShare: number;
  /** Track length preference distribution. */
  durationBuckets: DurationBucket[];
  /** Ratio of unique tracks to total plays (0..1; higher = more exploratory, lower = more looping). */
  discoveryRate: number;
  peakHour: number;
  chronotype: string;
  platforms: PlatformShare[];
  topTracks: RankedTrack[];
  topArtists: RankedArtist[];
  topAlbums: RankedAlbum[];
}

export interface AnnualReport {
  year: number;
  totalPlays: number;
  uniqueTracks: number;
  uniqueArtists: number;
  totalMinutes: number;
  activeDays: number;
  longestStreak: number;
  /** 12 months, index 0 = Jan .. 11 = Dec. */
  monthly: Array<{ month: number; count: number }>;
  busiestMonth: { month: number; count: number } | null;
  topTrack: RankedTrack | null;
  topTracks: RankedTrack[];
  topArtist: RankedArtist | null;
  topArtists: RankedArtist[];
  platforms: PlatformShare[];
  hourly: number[];
  peakHour: number;
  chronotype: string;
  lateNightTrack: { title: string; artist: string; cover?: string; playedAt: number } | null;
  busiestDay: { date: string; count: number; topTitle: string } | null;
  persona: {
    title: string;
    subtitle: string;
    tags: string[];
  };
}

export interface ListeningInsights {
  summary: ListeningSummary;
  years: number[];
  report: AnnualReport;
  /** True during the year-end window (Dec 20 – Jan 10) when the annual report surfaces. */
  isYearEndSeason: boolean;
}

export type AnnualReportSource = 'netease' | 'qq';

export interface PlatformAnnualYearItem {
  year: number;
  listenSeconds?: number;
  listenCount?: number;
}

export interface PlatformPersonalRankingItem {
  track: CatalogTrack;
  /** Exact play count when exposed by the platform (> 0). */
  playCount?: number;
  /** Relative heat score (1..100) when raw playCount is hidden by privacy settings. */
  score?: number;
}

export interface PlatformPersonalProfile {
  listenSongs?: number;
  accountDays?: number;
  level?: number;
  allTimeTracks?: PlatformPersonalRankingItem[];
  weekTracks?: PlatformPersonalRankingItem[];
}

/** The platform's own account statistics, separate from the local playback log. */
export interface PlatformAnnualReport {
  source: AnnualReportSource;
  years: number[];
  /** All years returned by the platform, ordered oldest → newest for multi-year charts. */
  yearlyHistory?: PlatformAnnualYearItem[];
  /** Signed-in user's own personal listening stats & rankings (NetEase). */
  personal?: PlatformPersonalProfile;
  report: {
    year: number;
    listenSeconds?: number;
    listenCount?: number;
    activeHour?: number;
    topTracks?: Array<{ track: CatalogTrack; listenCount: number }>;
    highlights?: Array<{ title: string; subtitle?: string }>;
  } | null;
}
