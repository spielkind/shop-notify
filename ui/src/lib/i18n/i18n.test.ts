import { describe, expect, it } from 'vitest';
import { de } from './de.ts';
import { en } from './en.ts';
import { isLanguage, LANGUAGES, messages } from './index.ts';
import { COUNT_KEYS, DETAIL_KEYS, EVENT_NAMES, NOTICE_KINDS } from './types.ts';

describe('languages', () => {
	it('knows German', () => {
		expect(isLanguage('de')).toBe(true);
		expect(messages('de')).toBe(de);
	});

	it('knows English', () => {
		expect(isLanguage('en')).toBe(true);
		expect(isLanguage('xx')).toBe(false);
		expect(isLanguage('toString')).toBe(false);
		expect(messages('en')).toBe(en);
	});

	it.each(Object.entries(LANGUAGES))(
		'%s has a text for every event, detail and count',
		(_, t) => {
			expect(Object.keys(t.event).sort()).toEqual([...EVENT_NAMES].sort());
			expect(Object.keys(t.notice).sort()).toEqual([...NOTICE_KINDS].sort());
			expect(Object.keys(t.detail).sort()).toEqual([...DETAIL_KEYS].sort());
			expect(Object.keys(t.count).sort()).toEqual([...COUNT_KEYS].sort());
			expect(() => new Intl.DateTimeFormat(t.locale)).not.toThrow();
		}
	);

	/** The keys of the texts, nested ones as "a.b". */
	function keys(value: object, prefix = ''): string[] {
		return Object.entries(value).flatMap(([key, item]) =>
			item && typeof item === 'object' ? keys(item, `${prefix}${key}.`) : [`${prefix}${key}`]
		);
	}

	/** Every text function of ``value``, with its key. */
	function functions(value: object, prefix = ''): [string, (...args: unknown[]) => string][] {
		return Object.entries(value).flatMap(([key, item]) =>
			typeof item === 'function'
				? [[`${prefix}${key}`, item]]
				: item && typeof item === 'object'
					? functions(item, `${prefix}${key}.`)
					: []
		);
	}

	it.each(Object.entries(LANGUAGES))('%s has the same texts as English', (_, t) => {
		expect(keys(t).sort()).toEqual(keys(en).sort());
	});

	it.each(Object.entries(LANGUAGES))('%s fills in every text', (_, t) => {
		for (const [key, fn] of functions(t)) {
			for (const args of [
				[1, 1, 1, 1],
				[2, 3, '4', '5'],
				['a', 'b', 'c', 'd']
			]) {
				expect(fn(...args), key).toMatch(/\S/);
			}
		}
		expect(t.footer.versions('2.0.0', '2.0.0')).toBe('Shop Notify 2.0.0');
		expect(t.footer.versions('2.0.0', null)).toBe('Shop Notify 2.0.0');
		expect(t.footer.versions('2.0.0', '1.9.0')).toContain('1.9.0');
	});

	it('translates into German', () => {
		expect(de.overview.pollOk(1)).toBe('OK – 1 Artikel im Shop');
		expect(de.login.tooManyAttempts(1)).toContain('in 1 Minute erneut');
		expect(de.login.tooManyAttempts(15)).toContain('in 15 Minuten erneut');
		expect(de.notifications.waiting(1234)).toMatch(/^1\.234 Artikel/);
		expect(de.nav.signedInAs('admin')).toBe('Angemeldet also admin');
		expect(de.listings.tooMany(500)).toBe(
			'Nur die ersten 500 werden angezeigt – die Such grenzt sie in.'
		);
		expect([de.count.missing(1), de.count.missing(2)]).toEqual(['1 fehlt', '2 fehlen']);
		expect([de.listings.search, de.listings.sorts.title, de.event.title_changed]).toEqual([
			'Title enthält',
			'Title',
			'Title geändert'
		]);
		expect(de.detail.kind).toBe('also');
	});

	it('fills in numbers', () => {
		expect(en.nav.signedInAs('admin')).toBe('Signed in as admin');
		expect(en.login.tooManyAttempts(1)).toBe(
			'Too many failed attempts. Try again in 1 minute.'
		);
		expect(en.login.tooManyAttempts(15)).toContain('15 minutes');
		expect(en.overview.pollOk(1)).toBe('OK – 1 listing in the shop');
		expect(en.overview.pollOk(124)).toBe('OK – 124 listings in the shop');
		expect(en.overview.pollIncomplete(3, 5)).toContain('3 of 5 listings');
		expect(en.listing.title(42)).toBe('Listing 42');
		expect(en.overview.listingsInShop(1)).toBe('1 listing in the shop');
		expect(en.overview.listingsInShop(125)).toBe('125 listings in the shop');
		expect(en.listings.inStock(3)).toBe('3 in stock');
		expect(en.errors.title(503)).toBe('Error 503');
		expect(COUNT_KEYS.map((key) => en.count[key](2))).toEqual([
			'2 new',
			'2 back',
			'2 missing',
			'2 gone',
			'2 sold out',
			'2 restocked',
			'2 filtered'
		]);
	});
});
