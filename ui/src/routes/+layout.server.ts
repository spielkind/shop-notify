import { getContext } from '#lib/server/context.ts';
import { UI_VERSION } from '#lib/server/version.ts';
import type { LayoutServerLoad } from './$types';

// Only rendered on the server: the browser gets HTML without any scripts
export const csr = false;

export const load: LayoutServerLoad = async ({ locals }) => {
	const user = locals.user?.name ?? null;
	// The versions only for signed-in users, not for anyone probing the sign-in page; the
	// pages show it themselves if the API is down, the footer then only lacks its version
	const versions = user
		? {
				ui: UI_VERSION,
				poller: await getContext()
					.api.health()
					.then(
						(health) => health.version || null,
						() => null
					)
			}
		: null;
	return { user, language: locals.language, timeZone: locals.timeZone, versions };
};
