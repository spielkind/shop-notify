<script lang="ts">
	import type { Poll } from '#lib/api-types.ts';
	import type { Formatter } from '#lib/format.ts';

	let { poll, f, now }: { poll: Poll; f: Formatter; now: number } = $props();
</script>

<span class="poll" data-result={poll.error ? 'failed' : poll.complete ? 'ok' : 'incomplete'}>
	<time datetime={poll.time}>{f.dateTime(poll.time)}</time>
	<span class="muted">({f.relative(poll.time, now)})</span> –
	{#if poll.error}
		{f.t.overview.pollFailed}: {poll.error}
	{:else if poll.complete}
		{f.t.overview.pollOk(poll.received ?? 0)}
	{:else}
		{f.t.overview.pollIncomplete(poll.received ?? 0, poll.reported ?? 0)}
	{/if}
	{#if f.pollChanges(poll)}<span class="muted">({f.pollChanges(poll)})</span>{/if}
</span>
