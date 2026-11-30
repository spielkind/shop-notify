<script lang="ts">
	import { resolve } from '$app/paths';
	import type { Event } from '#lib/api-types.ts';
	import type { Formatter } from '#lib/format.ts';
	import { shopName, withShop } from '#lib/shops.ts';

	let {
		events,
		f,
		showListing = true,
		showShop = false,
		shop = null
	}: {
		events: Event[];
		f: Formatter;
		showListing?: boolean;
		showShop?: boolean;
		/** The selected shop, kept in the links. */
		shop?: number | null;
	} = $props();

	function listingHref(id: number): string {
		return withShop(resolve('/listings/[id]', { id: String(id) }), shop);
	}
</script>

<table class="stack">
	<thead>
		<tr>
			<th scope="col">{f.t.columns.time}</th>
			{#if showListing}<th scope="col">{f.t.columns.listing}</th>{/if}
			{#if showShop}<th scope="col">{f.t.columns.shop}</th>{/if}
			<th scope="col">{f.t.columns.event}</th>
			<th scope="col">{f.t.columns.details}</th>
		</tr>
	</thead>
	<tbody>
		{#each events as event (event.id)}
			<tr>
				<td class="time" data-label={f.t.columns.time}>
					<time datetime={event.time}>{f.dateTime(event.time)}</time>
				</td>
				{#if showListing}
					<td class="title" data-label={f.t.columns.listing}>
						<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -- resolved in listingHref -->
						<a href={listingHref(event.listing_id)}>
							{event.title}
						</a>
					</td>
				{/if}
				{#if showShop}
					<td data-label={f.t.columns.shop}>{shopName(f.t, event) ?? ''}</td>
				{/if}
				<td data-label={f.t.columns.event}>
					<span class="tag" data-event={event.event}>{f.eventName(event.event)}</span>
				</td>
				<td class="details" data-label={f.t.columns.details}>{f.details(event)}</td>
			</tr>
		{/each}
	</tbody>
</table>
