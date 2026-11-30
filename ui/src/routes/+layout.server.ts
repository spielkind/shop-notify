import { getContext } from '#lib/server/context.ts';
import { positiveInt } from '#lib/server/load.ts';
import { UI_VERSION } from '#lib/server/version.ts';
import type { LayoutServerLoad } from './$types';

// Only rendered on the server: the browser gets HTML without any scripts
export const csr = false;

export const load: LayoutServerLoad = async ({ locals, url }) => {
	const user = locals.user?.name ?? null;
	const common = { user, language: locals.language, timeZone: locals.timeZone };
	if (!user) {
		// The versions and shops only for signed-in users, not for anyone probing the
		// sign-in page
		return { ...common, versions: null, shops: [], shop: null };
	}
	// The pages show it themselves if the API is down: the footer then only lacks the
	// poller's version, and there is no shop selection
	const { api } = getContext();
	const [poller, shops] = await Promise.all([
		api.health().then(
			(health) => health.version || null,
			() => null
		),
		api.shops().then(
			// Only the watched shops are shown anywhere
			(list) => list.shops.filter((shop) => shop.active),
			() => []
		)
	]);
	// ?shop=ID selects one of several shops; anything else shows them all
	const id = positiveInt(url.searchParams.get('shop'));
	const shop =
		shops.length > 1 && shops.some((item) => item.shop_id === id) ? (id as number) : null;
	return { ...common, versions: { ui: UI_VERSION, poller }, shops, shop };
};
