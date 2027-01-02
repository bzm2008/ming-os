/** Error with an HTTP status, surfaced to the UI as `{ error }`. Platform errors extend it. */
export class CatalogError extends Error {
  constructor(message: string, public readonly status = 502) {
    super(message);
  }
}

/** The catalog explicitly denied playback or delisted the recording. */
export class PlaybackUnavailableError extends CatalogError {}

/** The platform confirmed that it has no download URL for the requested recording. */
export class DownloadUnavailableError extends CatalogError {}
