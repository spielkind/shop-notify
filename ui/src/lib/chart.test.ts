import { describe, expect, it } from 'vitest';
import { CHART_HEIGHT, CHART_WIDTH, priceChart } from './chart.ts';

const eur = (amount: number) => ({ amount, divisor: 100, currency_code: 'EUR' });

describe('priceChart', () => {
	it('draws a step line from the first price until now', () => {
		const chart = priceChart(
			[
				{ time: '2026-10-01T00:00:00Z', price: eur(3000) },
				{ time: '2026-10-11T00:00:00Z', price: null },
				{ time: '2026-10-21T00:00:00Z', price: eur(2000) }
			],
			Date.parse('2026-10-31T00:00:00Z')
		)!;
		expect(chart.path).toBe('M8 28H397.3V132H592');
		expect(chart.points.map((point) => [point.x, point.y])).toEqual([
			[8, 28],
			[397.3, 132]
		]);
		expect(chart.highest).toEqual({ price: eur(3000), y: 28 });
		expect(chart.lowest).toEqual({ price: eur(2000), y: 132 });
		expect(chart.current).toEqual(eur(2000));
		expect(chart.from).toBe('2026-10-01T00:00:00Z');
		expect([CHART_WIDTH, CHART_HEIGHT]).toEqual([600, 160]);
	});

	it('only draws the prices in the latest currency', () => {
		const chart = priceChart(
			[
				{
					time: '2026-10-01T00:00:00Z',
					price: { amount: 5, divisor: 0, currency_code: 'USD' }
				},
				{
					time: '2026-10-02T00:00:00Z',
					price: { amount: 7, divisor: 0, currency_code: 'EUR' }
				}
			],
			// a clock behind the last change
			Date.parse('2026-10-01T00:00:00Z')
		)!;
		expect(chart.points).toHaveLength(1);
		expect(chart.path).toBe('M8 80H592');
	});

	it('skips prices with an invalid time', () => {
		const chart = priceChart(
			[
				{ time: 'yesterday', price: eur(100) },
				{ time: '2026-10-01T00:00:00Z', price: eur(2000) },
				{ time: '', price: eur(9000) }
			],
			Date.parse('2026-10-02T00:00:00Z')
		)!;
		expect(chart.points.map((point) => point.time)).toEqual(['2026-10-01T00:00:00Z']);
		expect(chart.highest.price).toEqual(eur(2000));
		expect(priceChart([{ time: 'x', price: eur(1) }], 0)).toBeNull();
	});

	it('needs a price', () => {
		expect(priceChart([], 0)).toBeNull();
		expect(priceChart([{ time: '2026-10-01T00:00:00Z', price: null }], 0)).toBeNull();
	});
});
