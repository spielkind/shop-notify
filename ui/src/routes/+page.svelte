<script lang="ts">
	import { resolve } from '$app/paths';
	import EventTable from '#lib/components/EventTable.svelte';
	import PollResult from '#lib/components/PollResult.svelte';
	import { localize } from '#lib/localize.ts';
	import { shopName, withShop } from '#lib/shops.ts';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();
	const f = $derived(localize(data));
	const several = $derived(data.shops.length > 1);
</script>

<h1>{f.t.overview.title}</h1>

{#if data.health.status !== 'ok'}
	<p class="notice error">{f.t.errors.unavailable}</p>
{:else}
	{#if !data.cards.length}
		<section>
			<h2>{f.t.overview.lastPoll}</h2>
			<p>
				{#if data.health.last_poll}
					<PollResult poll={data.health.last_poll} {f} now={data.now} />
				{:else}
					{f.t.overview.noPollYet}
				{/if}
			</p>
		</section>
	{/if}

	<div class="shop-cards">
		{#each data.cards as card (card.info.shop_id)}
			{@const info = card.info}
			{@const poll = info.last_poll}
			{@const interval = card.health?.interval ?? poll?.interval ?? null}
			<section class="shop-card">
				<h2>{shopName(f.t, info)}</h2>
				{#if card.health?.stale}
					<p class="notice warn" role="status">{f.t.overview.stale}</p>
				{/if}
				<dl>
					<dt>{f.t.overview.lastPoll}</dt>
					<dd>
						{#if poll}
							<PollResult {poll} {f} now={data.now} />
						{:else}
							{f.t.overview.notPolledYet}
						{/if}
					</dd>
					<dt>{f.t.overview.lastSuccess}</dt>
					<dd>
						{#if info.last_success}
							<time datetime={info.last_success}>
								{f.dateTime(info.last_success)}
							</time>
							<span class="muted">({f.relative(info.last_success, data.now)})</span>
						{:else}
							{f.t.overview.never}
						{/if}
					</dd>
					{#if card.health?.error}
						<dt>{f.t.overview.lastError}</dt>
						<dd class="error">{card.health.error}</dd>
					{/if}
					<dt>{f.t.nav.listings}</dt>
					<dd>
						<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -- resolved in withShop -->
						<a href={withShop(resolve('/listings'), several ? info.shop_id : null)}>
							{f.t.overview.listingsInShop(info.counts.listed)} →
						</a>
					</dd>
					<dt>{f.t.overview.newThisWeek}</dt>
					<dd>
						{card.newThisWeek === null
							? '–'
							: `${f.number(card.newThisWeek)}${card.moreNew ? '+' : ''}`}
					</dd>
					<dt>{f.t.overview.pending}</dt>
					<dd>{f.number(info.pending)}</dd>
					{#if interval !== null}
						<dt>{f.t.overview.interval}</dt>
						<dd>{f.every(interval)}</dd>
					{/if}
					{#if poll?.quota_limit != null && poll.quota_remaining != null}
						<dt>{f.t.overview.quota}</dt>
						<dd>
							{f.t.overview.quotaLeft(
								f.number(poll.quota_remaining),
								f.number(poll.quota_limit)
							)}
						</dd>
					{/if}
					<dt>{f.t.overview.notify}</dt>
					<dd>{info.config.notify.join(', ') || f.t.overview.notifyUntagged}</dd>
					<dt>{f.t.overview.filters}</dt>
					<dd>
						{#if info.config.filters.length}
							<ul class="plain">
								{#each info.config.filters as filter, i (i)}<li>{filter}</li>{/each}
							</ul>
						{:else}
							{f.t.overview.noFilters}
						{/if}
					</dd>
				</dl>
			</section>
		{/each}
	</div>

	<section>
		<h2>{f.t.overview.recentEvents}</h2>
		{#if data.events.length}
			<EventTable
				events={data.events}
				{f}
				showShop={several && data.shop === null}
				shop={data.shop}
			/>
			<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -- resolved in withShop -->
			<p><a href={withShop(resolve('/events'), data.shop)}>{f.t.overview.allEvents} →</a></p>
		{:else}
			<p>{f.t.events.none}</p>
		{/if}
	</section>
{/if}
