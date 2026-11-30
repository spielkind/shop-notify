<script lang="ts">
	import { resolve } from '$app/paths';
	import { localize } from '#lib/localize.ts';
	import { shopName, withShop } from '#lib/shops.ts';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();
	const f = $derived(localize(data));
	const showShop = $derived(data.shops.length > 1 && data.shop === null);
</script>

<h1>{f.t.polls.title}</h1>

{#if data.polls.length}
	<table class="stack">
		<thead>
			<tr>
				<th scope="col">{f.t.columns.time}</th>
				{#if showShop}<th scope="col">{f.t.columns.shop}</th>{/if}
				<th scope="col">{f.t.polls.result}</th>
				<th scope="col" class="number">{f.t.polls.listings}</th>
				<th scope="col">{f.t.polls.changes}</th>
			</tr>
		</thead>
		<tbody>
			{#each data.polls as poll (poll.id)}
				{@const result = poll.error ? 'failed' : poll.complete ? 'ok' : 'incomplete'}
				<tr data-result={result}>
					<td class="time" data-label={f.t.columns.time}>
						<time datetime={poll.time}>{f.dateTime(poll.time)}</time>
					</td>
					{#if showShop}
						<td data-label={f.t.columns.shop}>{shopName(f.t, poll) ?? ''}</td>
					{/if}
					<td data-label={f.t.polls.result}>
						{#if poll.error}
							<span class="tag" data-result="failed">{f.t.polls.failed}</span>
							<span class="details">{poll.error}</span>
						{:else if poll.complete}
							<span class="tag" data-result="ok">{f.t.polls.complete}</span>
						{:else}
							<span class="tag" data-result="incomplete">{f.t.polls.incomplete}</span>
						{/if}
					</td>
					<td class="number" data-label={f.t.polls.listings}>
						{#if poll.received !== null}{poll.received}/{poll.reported}{/if}
					</td>
					<td class="details" data-label={f.t.polls.changes}>
						{f.pollChanges(poll) || f.t.polls.noChanges}
					</td>
				</tr>
			{/each}
		</tbody>
	</table>
{:else}
	<p>{f.t.polls.none}</p>
{/if}

<p class="paging">
	<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -- resolved in withShop -->
	{#if data.newest}<a href={withShop(resolve('/polls'), data.shop)}>← {f.t.polls.newest}</a>{/if}
	<!-- eslint-disable-next-line svelte/no-navigation-without-resolve -- only a query string for this page -->
	{#if data.older}<a href={data.older}>{f.t.polls.older} →</a>{/if}
</p>
