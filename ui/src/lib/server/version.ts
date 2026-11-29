import pkg from '../../../package.json' with { type: 'json' };

/** Version of the web UI, as released (the same as the poller's in one release). */
export const UI_VERSION: string = pkg.version;
