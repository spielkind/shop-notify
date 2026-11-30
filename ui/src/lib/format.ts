import type { Event, Money, Poll } from './api-types.ts';
import type { Messages } from './i18n/types.ts';
import { COUNT_KEYS, DETAIL_KEYS, EVENT_NAMES, NOTICE_KINDS } from './i18n/types.ts';

/** Details that hold a Unix timestamp. */
const TIMESTAMPS = new Set([
	'created',
	'renewed',
	'active_since',
	'modified',
	'since',
	'last_seen',
	'sold_out_since'
]);

function isOneOf<T extends string>(list: readonly T[], value: string): value is T {
	return (list as readonly string[]).includes(value);
}

/** Formats values for one language and time zone. */
export class Formatter {
	readonly t: Messages;
	readonly #dateTime: Intl.DateTimeFormat;
	readonly #date: Intl.DateTimeFormat;
	readonly #day: Intl.DateTimeFormat;
	readonly #dayKey: Intl.DateTimeFormat;
	readonly #relative: Intl.RelativeTimeFormat;

	constructor(t: Messages, timeZone: string) {
		this.t = t;
		this.#dateTime = new Intl.DateTimeFormat(t.locale, {
			dateStyle: 'medium',
			timeStyle: 'short',
			timeZone
		});
		this.#date = new Intl.DateTimeFormat(t.locale, { dateStyle: 'medium', timeZone });
		// Formats the day of a key (see dayLabel), not a point in time
		this.#day = new Intl.DateTimeFormat(t.locale, { dateStyle: 'full', timeZone: 'UTC' });
		this.#dayKey = new Intl.DateTimeFormat('en-CA', {
			year: 'numeric',
			month: '2-digit',
			day: '2-digit',
			timeZone
		});
		this.#relative = new Intl.RelativeTimeFormat(t.locale, { numeric: 'auto' });
	}

	/** A date without the time. */
	date(value: string): string {
		return this.#date.format(Date.parse(value));
	}

	number(n: number): string {
		return n.toLocaleString(this.t.locale);
	}

	/** How long ago (or from now) ``value`` is, e.g. "5 minutes ago", seen at ``now`` (ms). */
	relative(value: string, now: number): string {
		const seconds = (Date.parse(value) - now) / 1000;
		const abs = Math.abs(seconds);
		const [amount, unit]: [number, Intl.RelativeTimeFormatUnit] =
			abs < 60
				? [seconds, 'second']
				: abs < 3600
					? [seconds / 60, 'minute']
					: abs < 86400
						? [seconds / 3600, 'hour']
						: [seconds / 86400, 'day'];
		return this.#relative.format(Math.round(amount), unit);
	}

	/** The day of ``value`` in the time zone, as YYYY-MM-DD. */
	dayKey(value: string | number): string {
		return this.#dayKey.format(typeof value === 'number' ? value : Date.parse(value));
	}

	/** "Today", "Yesterday" or the date of the day ``key`` (from ``dayKey``), seen at ``now``. */
	dayLabel(key: string, now: number): string {
		const today = this.dayKey(now);
		const [y, m, d] = today.split('-').map(Number) as [number, number, number];
		const yesterday = new Date(Date.UTC(y, m - 1, d - 1)).toISOString().slice(0, 10);
		if (key === today) {
			return this.t.events.today;
		}
		if (key === yesterday) {
			return this.t.events.yesterday;
		}
		return this.#day.format(Date.parse(`${key}T12:00:00Z`));
	}

	/** Events (newest first) grouped by their day in the time zone. */
	byDay<T extends { time: string }>(
		events: T[],
		now: number
	): { key: string; label: string; events: T[] }[] {
		const groups: { key: string; label: string; events: T[] }[] = [];
		for (const event of events) {
			const key = this.dayKey(event.time);
			let group = groups.at(-1);
			if (group?.key !== key) {
				group = { key, label: this.dayLabel(key, now), events: [] };
				groups.push(group);
			}
			group.events.push(event);
		}
		return groups;
	}

	/** An ISO 8601 time from the API, or seconds since the epoch. */
	dateTime(value: string | number): string {
		return this.#dateTime.format(typeof value === 'number' ? value * 1000 : Date.parse(value));
	}

	money(money: Money): string {
		const value = money.amount / (money.divisor || 1);
		try {
			return new Intl.NumberFormat(this.t.locale, {
				style: 'currency',
				currency: money.currency_code
			}).format(value);
		} catch {
			return `${value.toFixed(2)} ${money.currency_code}`;
		}
	}

	#unit(seconds: number): [number, 'minute' | 'hour' | 'day'] {
		return seconds < 3600
			? [seconds / 60, 'minute']
			: seconds < 2 * 86400
				? [seconds / 3600, 'hour']
				: [seconds / 86400, 'day'];
	}

	/** How often, e.g. "every 5 minutes" or "every hour". */
	every(seconds: number): string {
		const [value, unit] = this.#unit(seconds);
		return value === 1
			? this.t.overview.everyOne[unit]
			: this.t.overview.every(this.duration(seconds));
	}

	duration(seconds: number): string {
		const [value, unit] = this.#unit(seconds);
		return new Intl.NumberFormat(this.t.locale, {
			style: 'unit',
			unit,
			unitDisplay: 'long',
			maximumFractionDigits: value < 10 ? 1 : 0
		}).format(value);
	}

	eventName(name: string): string {
		return isOneOf(EVENT_NAMES, name) ? this.t.event[name] : name;
	}

	notice(kind: string): string {
		return isOneOf(NOTICE_KINDS, kind) ? this.t.notice[kind] : kind;
	}

	/** What changed in a poll, e.g. "2 new, 1 sold out"; empty if nothing. */
	pollChanges(poll: Poll): string {
		return COUNT_KEYS.filter((key) => poll[key] > 0)
			.map((key) => this.t.count[key](poll[key]))
			.join(', ');
	}

	/** The details of an event as one line, e.g. "was: 24.99 USD, now: 19.99 USD". */
	details(event: Pick<Event, 'details'>): string {
		return Object.entries(event.details)
			.filter(([, value]) => value !== null && value !== '')
			.map(([key, value]) => {
				const label = isOneOf(DETAIL_KEYS, key) ? this.t.detail[key] : key;
				return `${label}: ${this.#detailValue(key, value)}`;
			})
			.join(', ');
	}

	#detailValue(key: string, value: unknown): string {
		if (typeof value === 'number' && TIMESTAMPS.has(key)) {
			return this.dateTime(value);
		}
		if (typeof value === 'number' && key === 'seconds') {
			return this.duration(value);
		}
		if (typeof value === 'string' && key === 'kind') {
			return this.notice(value);
		}
		return typeof value === 'string' ? value : JSON.stringify(value);
	}
}
