<script lang="ts">
	import { CHART_HEIGHT, CHART_WIDTH, type PriceChart } from '#lib/chart.ts';
	import type { Formatter } from '#lib/format.ts';

	let { chart, f }: { chart: PriceChart; f: Formatter } = $props();
	const description = $derived(
		f.t.listing.chartDescription(
			f.date(chart.from),
			f.money(chart.lowest.price),
			f.money(chart.highest.price),
			f.money(chart.current)
		)
	);
	const single = $derived(chart.lowest.y === chart.highest.y);
</script>

<figure class="price-chart">
	<svg
		viewBox="0 0 {CHART_WIDTH} {CHART_HEIGHT}"
		role="img"
		aria-labelledby="price-chart-title price-chart-desc"
	>
		<title id="price-chart-title">{f.t.listing.priceHistory}</title>
		<desc id="price-chart-desc">{description}</desc>
		<path class="line" d={chart.path} fill="none" />
		{#each chart.points as point, i (i)}
			<circle class="dot" cx={point.x} cy={point.y} r="3.5" />
		{/each}
		<text class="label" x="8" y={chart.highest.y - 9}>
			{single ? '' : `${f.t.listing.highest} `}{f.money(chart.highest.price)}
		</text>
		{#if !single}
			<text class="label" x="8" y={chart.lowest.y + 20}>
				{f.t.listing.lowest}
				{f.money(chart.lowest.price)}
			</text>
		{/if}
	</svg>
	<table class="visually-hidden">
		<caption>{f.t.listing.priceHistory}</caption>
		<thead>
			<tr>
				<th scope="col">{f.t.listing.since}</th>
				<th scope="col">{f.t.listing.price}</th>
			</tr>
		</thead>
		<tbody>
			{#each chart.points as point, i (i)}
				<tr>
					<td><time datetime={point.time}>{f.dateTime(point.time)}</time></td>
					<td>{f.money(point.price)}</td>
				</tr>
			{/each}
		</tbody>
	</table>
</figure>
