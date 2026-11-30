import { error } from '@sveltejs/kit';
import { getContext } from '#lib/server/context.ts';
import { fromApi, positiveInt } from '#lib/server/load.ts';
import type { PageServerLoad } from './$types';

export const load: PageServerLoad = async ({ params, parent }) => {
	const id = positiveInt(params.id);
	if (id === undefined) {
		error(404, 'Not found');
	}
	const [{ shops }, detail] = await Promise.all([
		parent(),
		fromApi(getContext().api.listing(id))
	]);
	// Only listings of the watched shops (and of 1.x data not assigned to a shop yet)
	const shop = detail.listing.shop_id;
	if (shop !== null && !shops.some((item) => item.shop_id === shop)) {
		error(404, 'Not found');
	}
	return { ...detail, now: Date.now() };
};
