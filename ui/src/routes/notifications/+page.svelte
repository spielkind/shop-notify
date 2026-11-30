<script lang="ts">
	import { localize } from '#lib/localize.ts';
	import type { PageProps } from './$types';

	let { data }: PageProps = $props();
	const f = $derived(localize(data));

	function groupName(name: string): string {
		return name === 'immediate' ? f.t.notifications.immediate : name;
	}

	function cadence(name: string): string {
		return Object.hasOwn(f.t.notifications.cadences, name)
			? f.t.notifications.cadences[name as keyof typeof f.t.notifications.cadences]
			: name;
	}
</script>

<h1>{f.t.notifications.title}</h1>
<p class="muted">{f.t.notifications.intro}</p>

{#if data.queue.groups.length}
	<table class="stack">
		<thead>
			<tr>
				<th scope="col">{f.t.notifications.group}</th>
				<th scope="col">{f.t.notifications.cadence}</th>
				<th scope="col" class="number">{f.t.notifications.queued}</th>
				<th scope="col" class="number">{f.t.notifications.failed}</th>
				<th scope="col" class="number">{f.t.notifications.held}</th>
				<th scope="col">{f.t.notifications.nextDue}</th>
			</tr>
		</thead>
		<tbody>
			{#each data.queue.groups as group (group.name)}
				<tr data-result={group.failed ? 'failed' : undefined}>
					<th scope="row" data-label={f.t.notifications.group}>
						{groupName(group.name)}
					</th>
					<td data-label={f.t.notifications.cadence}>
						{cadence(group.cadence)}
						{#if group.next_digest}
							<span class="details">
								– {f.t.notifications.nextDigest}:
								<time datetime={group.next_digest}>
									{f.dateTime(group.next_digest)}
								</time>
							</span>
						{/if}
					</td>
					<td class="number" data-label={f.t.notifications.queued}>
						{f.number(group.queued)}
						{#if group.queued}
							<span class="details">
								({f.t.notifications.listings(group.listings)})
							</span>
						{/if}
					</td>
					<td class="number" data-label={f.t.notifications.failed}>
						{#if group.failed}
							<span class="tag" data-result="failed">{f.number(group.failed)}</span>
						{:else}
							0
						{/if}
						{#if group.last_failure}
							<span class="details">
								{f.t.notifications.lastFailure(f.dateTime(group.last_failure))}
							</span>
						{/if}
					</td>
					<td class="number" data-label={f.t.notifications.held}>
						{f.number(group.held)}
					</td>
					<td data-label={f.t.notifications.nextDue}>
						{#if group.next_due === null}
							–
						{:else if Date.parse(group.next_due) <= data.now}
							{f.t.notifications.nextPoll}
						{:else}
							<time datetime={group.next_due}>{f.dateTime(group.next_due)}</time>
							<span class="muted">({f.relative(group.next_due, data.now)})</span>
						{/if}
					</td>
				</tr>
			{/each}
		</tbody>
	</table>
{:else}
	<p>{f.t.notifications.none}</p>
{/if}

{#if data.queue.waiting}
	<p class="notice">{f.t.notifications.waiting(data.queue.waiting)}</p>
{/if}
