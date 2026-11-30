import type { Money, PricePoint } from './api-types.ts';

export const CHART_WIDTH = 600;
export const CHART_HEIGHT = 160;
const LEFT = 8;
const RIGHT = 8;
const TOP = 28;
const BOTTOM = 28;

export interface PriceChart {
	/** The step line: each price is valid until the next one, the last one until now. */
	path: string;
	/** The prices with their position, oldest first. */
	points: { time: string; price: Money; x: number; y: number }[];
	lowest: { price: Money; y: number };
	highest: { price: Money; y: number };
	current: Money;
	from: string;
}

const round = (n: number) => Math.round(n * 10) / 10;

/**
 * The geometry of the price chart of a listing, or null if it never had a price. Only the
 * prices in the currency of the latest one are drawn (a shop rarely changes its currency).
 */
export function priceChart(prices: PricePoint[], now: number): PriceChart | null {
	const priced = prices.filter(
		(point): point is { time: string; price: Money } =>
			!!point.price && Number.isFinite(Date.parse(point.time))
	);
	const latest = priced.at(-1);
	if (!latest) {
		return null;
	}
	const currency = latest.price.currency_code;
	const points = priced.filter((point) => point.price.currency_code === currency);
	const value = (money: Money) => money.amount / (money.divisor || 1);
	const values = points.map((point) => value(point.price));
	const min = Math.min(...values);
	const max = Math.max(...values);

	const start = Date.parse(points[0]!.time);
	const end = Math.max(now, Date.parse(latest.time), start + 1);
	const x = (time: number) =>
		round(LEFT + ((time - start) / (end - start)) * (CHART_WIDTH - LEFT - RIGHT));
	const middle = TOP + (CHART_HEIGHT - TOP - BOTTOM) / 2;
	const y = (v: number) =>
		max === min
			? middle
			: round(TOP + ((max - v) / (max - min)) * (CHART_HEIGHT - TOP - BOTTOM));

	const placed = points.map((point, i) => ({
		...point,
		x: x(Date.parse(point.time)),
		y: y(values[i]!)
	}));
	const [first, ...rest] = placed;
	const path = [
		`M${first!.x} ${first!.y}`,
		...rest.map((point) => `H${point.x}V${point.y}`),
		`H${x(end)}`
	].join('');
	const at = (v: number) => points[values.indexOf(v)]!.price;
	return {
		path,
		points: placed,
		lowest: { price: at(min), y: y(min) },
		highest: { price: at(max), y: y(max) },
		current: latest.price,
		from: first!.time
	};
}
