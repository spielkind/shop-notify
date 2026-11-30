<script lang="ts">
	import { resolve } from '$app/paths';
	import type { Event } from '#lib/api-types.ts';
	import type { Formatter } from '#lib/format.ts';
	import { shopName } from '#lib/shops.ts';

	let {
		events,
		f,
		showListing = true,
		showShop = false
	}: { events: Event[]; f: Formatter; showListing?: boolean; showShop?: boolean } = $props();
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
						<a href={resolve('/listings/[id]', { id: String(event.listing_id) })}>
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
