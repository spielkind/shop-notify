<script lang="ts">
	import { resolve } from '$app/paths';
	import '../app.css';
	import { page } from '$app/state';
	import { localize } from '#lib/localize.ts';
	import { shopName, withShop } from '#lib/shops.ts';
	import type { LayoutProps } from './$types';

	let { data, children }: LayoutProps = $props();
	const f = $derived(localize(data));
	const links = $derived(
		[
			{ path: resolve('/'), label: f.t.nav.overview },
			{ path: resolve('/listings'), label: f.t.nav.listings },
			{ path: resolve('/events'), label: f.t.nav.events },
			{ path: resolve('/polls'), label: f.t.nav.polls },
			{ path: resolve('/notifications'), label: f.t.nav.notifications }
		].map((link) => ({ ...link, href: withShop(link.path, data.shop) }))
	);
	// The shop selection keeps the page, but not its filters (they may not fit another shop)
	const shopLinks = $derived(
		// The notification queue is the same for all shops
		data.shops.length > 1 && page.url.pathname !== resolve('/notifications')
			? [
					{ id: null, label: f.t.shops.all },
					...data.shops.map((shop) => ({
						id: shop.shop_id,
						label: shopName(f.t, shop) as string
					}))
				].map((item) => ({ ...item, href: withShop(page.url.pathname, item.id) }))
			: []
	);
</script>

<svelte:head>
	<title>{f.t.appName}</title>
</svelte:head>

{#snippet navLinks()}
	{#each links as link (link.path)}
		<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -- resolved above -->
		<a href={link.href} aria-current={page.url.pathname === link.path ? 'page' : undefined}>
			{link.label}
		</a>
	{/each}
{/snippet}

{#if data.user}
	<header>
		<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -- resolved in withShop -->
		<a class="brand" href={withShop(resolve('/'), data.shop)}>{f.t.appName}</a>
		<nav class="wide" aria-label={f.t.nav.main}>
			{@render navLinks()}
		</nav>
		<details class="menu">
			<summary>{f.t.nav.menu}</summary>
			<nav aria-label={f.t.nav.mobile}>
				{@render navLinks()}
			</nav>
		</details>
		<form method="POST" action={resolve('/logout')}>
			<span class="muted">{f.t.nav.signedInAs(data.user)}</span>
			<button type="submit">{f.t.nav.logout}</button>
		</form>
	</header>
	{#if shopLinks.length}
		<nav class="shops tabs" aria-label={f.t.shops.label}>
			{#each shopLinks as item (item.id)}
				<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -- the current page -->
				<a href={item.href} aria-current={data.shop === item.id ? 'true' : undefined}>
					{item.label}
				</a>
			{/each}
		</nav>
	{/if}
{/if}

<main>
	{@render children()}
</main>

{#if data.versions}
	<footer class="muted">
		{f.t.footer.versions(data.versions.ui, data.versions.poller)}
	</footer>
{/if}
