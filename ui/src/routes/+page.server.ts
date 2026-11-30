import { getContext } from '#lib/server/context.ts';
import { fromApi } from '#lib/server/load.ts';
import type { PageServerLoad } from './$types';

const WEEK = 7 * 86400 * 1000;
/** New listings counted per shop; "500+" beyond. */
const MAX_NEW = 500;

export const load: PageServerLoad = async ({ parent }) => {
	const { shops, shop } = await parent();
	const { api } = getContext();
	const health = await fromApi(api.health());
	const now = Date.now();
	if (health.status !== 'ok') {
		return { health, cards: [], events: [], now };
	}
	const selected = shops.filter((item) => shop === null || item.shop_id === shop);
	const since = new Date(now - WEEK).toISOString().replace(/\.\d+Z$/, 'Z');
	const [events, ...news] = await Promise.all([
		fromApi(api.events({ limit: 10, shop: shop ?? undefined })),
		// A failed count only leaves out the count, not the whole overview
		...selected.map((item) =>
			api
				.events({ event: 'new', shop: item.shop_id, since, limit: MAX_NEW })
				.catch((e: unknown) => {
					console.error(`API error counting new listings: ${(e as Error).message}`);
					return null;
				})
		)
	]);
	const cards = selected.map((info, i) => ({
		info,
		health: health.shops.find((item) => item.shop_id === info.shop_id) ?? null,
		newThisWeek: news[i]?.events.length ?? null,
		moreNew: news[i]?.next != null
	}));
	return { health, cards, events: events.events, now };
};
