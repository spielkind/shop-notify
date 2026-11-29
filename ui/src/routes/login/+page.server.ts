import { fail, redirect } from '@sveltejs/kit';
import { getContext } from '#lib/server/context.ts';
import { now } from '#lib/server/db.ts';
import { createSession, SESSION_COOKIE } from '#lib/server/sessions.ts';
import { hasUsers, verifyLogin } from '#lib/server/users.ts';
import type { Actions, PageServerLoad } from './$types';

/** Only local paths, so that the login can't redirect to another site. */
function target(url: URL): string {
	const path = url.searchParams.get('redirectTo') ?? '/';
	// Browsers drop tabs and line breaks and treat \ as /, so "/\t/evil" means "//evil"
	// eslint-disable-next-line no-control-regex
	if (!path.startsWith('/') || /[\x00-\x1f\x7f\\]/.test(path)) {
		return '/';
	}
	const parsed = new URL(path, url.origin);
	return parsed.origin === url.origin ? parsed.pathname + parsed.search : '/';
}

export const load: PageServerLoad = ({ locals, url }) => {
	if (locals.user) {
		redirect(303, target(url));
	}
	return { noUsers: !hasUsers(getContext().db) };
};

export const actions: Actions = {
	default: async ({ cookies, getClientAddress, request, url }) => {
		const { config, db, limiter } = getContext();
		const form = await request.formData();
		const username = String(form.get('username') ?? '').trim();
		const password = String(form.get('password') ?? '');
		let address: string;
		try {
			address = getClientAddress();
		} catch {
			// ADDRESS_HEADER is set, but the request didn't come through the proxy: without
			// an address, the limit of failed sign-ins couldn't tell the clients apart
			console.warn(
				'Sign-in without a client address: check ADDRESS_HEADER and the reverse proxy'
			);
			return fail(400, { username, noAddress: true });
		}

		const time = now();
		const wait = limiter.retryAfter(username, address, time);
		if (wait > 0) {
			return fail(429, { username, minutes: Math.ceil(wait / 60) });
		}
		// Counted before the (slow) password check, so concurrent attempts see it
		limiter.failed(username, address, time);
		const user = await verifyLogin(db, username, password);
		if (!user) {
			console.warn(
				`Failed sign-in for ${JSON.stringify(username.slice(0, 64))} from ${address}`
			);
			return fail(400, { username, invalid: true });
		}
		limiter.succeeded(username, address, time);
		const days = config.sessionDays;
		cookies.set(SESSION_COOKIE, createSession(db, user.id, days, time), {
			path: '/',
			httpOnly: true,
			secure: true,
			sameSite: 'lax',
			maxAge: days * 86400
		});
		redirect(303, target(url));
	}
};
