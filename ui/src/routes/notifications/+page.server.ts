import { getContext } from '#lib/server/context.ts';
import { fromApi } from '#lib/server/load.ts';
import type { PageServerLoad } from './$types';

export const load: PageServerLoad = async () => {
	const queue = await fromApi(getContext().api.queue());
	return { queue, now: Date.now() };
};
