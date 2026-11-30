import { createRawSnippet } from 'svelte';
import { render } from 'svelte/server';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import ErrorPage from '../routes/+error.svelte';
import Layout from '../routes/+layout.svelte';
import Overview from '../routes/+page.svelte';
import Events from '../routes/events/+page.svelte';
import Listing from '../routes/listings/[id]/+page.svelte';
import Listings from '../routes/listings/+page.svelte';
import Login from '../routes/login/+page.svelte';
import Notifications from '../routes/notifications/+page.svelte';
import Polls from '../routes/polls/+page.svelte';
import { event, listingPage, poll, shopHealth, shopInfo, storedListing } from './helpers.ts';

const state = vi.hoisted(() => ({
	page: { url: new URL('https://shop.example.com/'), status: 200, data: {} as object }
}));
vi.mock('$app/state', () => state);

const base = {
	user: 'admin',
	language: 'en' as const,
	timeZone: 'Europe/Berlin',
	shops: [shopInfo()],
	shop: null
};
/** Two watched shops, the second one configured by ID only. */
const twoShops = { shops: [shopInfo(), shopInfo({ shop_id: 2, name: null })] };
const NOW = Date.parse('2026-10-28T12:00:00Z');
const XSS = '<script>alert(1)</script>';

/** The HTML of a page for ``data`` (and ``form``). */
function html(component: unknown, data: object, form: object | null = null): string {
	const props = { data: { ...base, ...data }, form, params: {} };
	return render(component as never, { props } as never).body;
}

beforeEach(() => {
	state.page = { url: new URL('https://shop.example.com/'), status: 200, data: {} };
});

describe('layout', () => {
	const children = createRawSnippet(() => ({ render: () => '<p>content</p>' }));

	it('shows the navigation to signed-in users', () => {
		state.page.url = new URL('https://shop.example.com/listings');
		const body = render(Layout as never, { props: { data: base, children } } as never).body;
		expect(body).toContain('<a href="/listings" aria-current="page">Listings</a>');
		expect(body).toContain('<a href="/events">Events</a>');
		expect(body).toContain('Signed in as admin');
		expect(body).toContain('<form method="POST" action="/logout">');
		expect(body).toContain('<p>content</p>');
		expect(body).not.toContain('<footer');
	});

	it('keeps the selected shop in the navigation and lets it be changed', () => {
		state.page.url = new URL('https://shop.example.com/events?shop=2&q=x');
		const data = { ...base, ...twoShops, shop: 2 };
		const body = render(Layout as never, { props: { data, children } } as never).body;
		expect(body).toContain('<a href="/listings?shop=2">Listings</a>');
		expect(body).toContain('<a class="brand" href="/?shop=2">');
		expect(body).toMatch(/<a href="\/events\?shop=2" aria-current="page">Events<\/a>/);
		expect(body).toContain('<a href="/notifications?shop=2">Notifications</a>');
		expect(body).toContain('<nav class="shops tabs" aria-label="Shop">');
		expect(body).toContain('<a href="/events">All shops</a>');
		expect(body).toContain('<a href="/events?shop=1">mabgraves</a>');
		expect(body).toContain('<a href="/events?shop=2" aria-current="true">Shop 2</a>');
		// the collapsible menu for narrow screens
		expect(body).toContain('<details class="menu"><summary>Menu</summary>');
		// two navigations, told apart
		expect(body).toContain('<nav class="wide" aria-label="Main">');
		expect(body).toContain('<nav aria-label="Main (menu)">');
	});

	it('has no shop selection on the notifications page, which is for all shops', () => {
		state.page.url = new URL('https://shop.example.com/notifications?shop=2');
		const data = { ...base, ...twoShops, shop: 2 };
		const body = render(Layout as never, { props: { data, children } } as never).body;
		expect(body).not.toContain('All shops');
		expect(body).toContain('<a href="/listings?shop=2">Listings</a>');
	});

	it('has no shop selection with a single shop', () => {
		const body = render(Layout as never, { props: { data: base, children } } as never).body;
		expect(body).not.toContain('All shops');
		expect(body).toContain('<a href="/listings">Listings</a>');
	});

	it('shows the deployed version in the footer', () => {
		const same = { ...base, versions: { ui: '1.9.1', poller: '1.9.1' } };
		let body = render(Layout as never, { props: { data: same, children } } as never).body;
		expect(body).toMatch(/<footer[^>]*>\s*Shop Notify 1\.9\.1\s*<\/footer>/);
		const differ = { ...base, versions: { ui: '1.9.1', poller: '1.9.0' } };
		body = render(Layout as never, { props: { data: differ, children } } as never).body;
		expect(body).toContain('Shop Notify 1.9.1 (web UI), 1.9.0 (poller)');
		const unknown = { ...base, versions: { ui: '1.9.1', poller: null } };
		body = render(Layout as never, { props: { data: unknown, children } } as never).body;
		expect(body).toMatch(/Shop Notify 1\.9\.1\s*<\/footer>/);
	});

	it('shows only the content to visitors', () => {
		const data = { ...base, user: null };
		const body = render(Layout as never, { props: { data, children } } as never).body;
		expect(body).not.toContain('<nav');
		expect(body).toContain('<p>content</p>');
	});
});

describe('overview', () => {
	const ok = { status: 'ok', version: '2.0.0', schema_version: 6, last_poll: poll(), shops: [] };
	const card = (changes = {}) => ({
		info: shopInfo(),
		health: shopHealth(),
		newThisWeek: 4,
		moreNew: false,
		...changes
	});

	it('shows a card for the shop and the recent events', () => {
		const body = html(Overview, {
			health: ok,
			cards: [
				card({
					info: shopInfo({
						last_poll: poll({ new: 2, sold_out: 1 }),
						config: { notify: ['family', 'second'], filters: [XSS, 'price <= 150'] },
						pending: 3
					})
				})
			],
			events: [event({ title: XSS })],
			now: NOW
		});
		expect(body).toContain('<h2>mabgraves</h2>');
		expect(body).toContain('<dt>Last poll</dt>');
		expect(body).toContain('28 Oct 2026, 12:00');
		expect(body).toContain('(1 hour ago)');
		expect(body).toContain('OK – 125 listings in the shop');
		expect(body).toContain('(2 new, 1 sold out)');
		expect(body).toContain('<a href="/listings">125 listings in the shop →</a>');
		expect(body).toMatch(/New in the last 7 days<\/dt>\s*<dd>\s*4\s*<\/dd>/);
		expect(body).toMatch(/Notifications waiting<\/dt>\s*<dd>3<\/dd>/);
		expect(body).toContain('every 5 minutes');
		expect(body).toContain('4,900 of 5,000');
		expect(body).toContain('<dd>family, second</dd>');
		expect(body).toContain('<li>price &lt;= 150</li>');
		expect(body).not.toContain('No successful poll');
		expect(body).not.toContain('Last error');
		// a single shop: no shop column
		expect(body).not.toContain('<th scope="col">Shop</th>');
		// listing titles and filters are escaped
		expect(body).toContain('&lt;script>alert(1)&lt;/script>');
		expect(body).not.toContain(XSS);
	});

	it('shows a card per shop, warning about stale ones', () => {
		const body = html(Overview, {
			...twoShops,
			health: ok,
			cards: [
				card({ health: shopHealth({ stale: true, error: 'Etsy is down' }), moreNew: true }),
				card({
					info: shopInfo({
						shop_id: 2,
						name: null,
						last_poll: null,
						last_success: null
					}),
					health: null
				})
			],
			events: [event()],
			now: NOW
		});
		expect(body).toContain('No successful poll for a while');
		expect(body).toMatch(/Last error<\/dt>\s*<dd class="error">Etsy is down<\/dd>/);
		expect(body).toMatch(/<dd>\s*4\+\s*<\/dd>/);
		expect(body).toContain('<h2>Shop 2</h2>');
		expect(body).toContain('Not polled yet.');
		expect(body).toMatch(/Last successful poll<\/dt>\s*<dd>(<!--[^>]*-->)?never/);
		expect(body).toContain('none – only recipients without shop tags');
		expect(body).toContain('none – only the global ones');
		expect(body).toContain('<a href="/listings?shop=2">');
		// several shops: the shop of each event
		expect(body).toContain('<th scope="col">Shop</th>');
		expect(body).toContain('data-label="Shop">mabgraves</td>');
	});

	it("leaves out what a poll of 1.x didn't record", () => {
		const old = poll({ interval: null, quota_limit: null, quota_remaining: null });
		const body = html(Overview, {
			health: ok,
			cards: [card({ info: shopInfo({ last_poll: old }), health: null, newThisWeek: null })],
			events: [],
			now: NOW
		});
		expect(body).toMatch(/New in the last 7 days<\/dt>\s*<dd>\s*–\s*<\/dd>/);
		expect(body).not.toContain('Poll interval');
		expect(body).not.toContain('Etsy requests left');
	});

	it.each([
		[poll({ error: 'Etsy is down' }), 'Failed: Etsy is down'],
		[
			poll({ complete: false, received: 3, reported: 5 }),
			'Incomplete answer from Etsy – 3 of 5'
		],
		[poll({ complete: false, received: null, reported: null }), 'Etsy – 0 of 0 listings'],
		[poll({ received: null }), 'OK – 0 listings in the shop'],
		[null, 'hasn’t polled the shop yet']
	])('shows the last poll without shops %#', (lastPoll, text) => {
		const body = html(Overview, {
			health: { ...ok, last_poll: lastPoll },
			cards: [],
			events: [],
			now: NOW
		});
		expect(body).toContain('<h2>Last poll</h2>');
		expect(body).toContain(text);
		expect(body).toContain('No events match.');
	});

	it('says when the history is unavailable', () => {
		const body = html(Overview, {
			health: { ...ok, status: 'unavailable', last_poll: null },
			cards: [],
			events: [],
			now: NOW
		});
		expect(body).toContain('The history is not available right now');
		expect(body).not.toContain('Last poll');
	});
});

describe('notifications', () => {
	const group = {
		name: 'immediate',
		cadence: 'immediate',
		next_digest: null,
		queued: 2,
		listings: 1,
		failed: 1,
		last_failure: '2026-10-28T11:30:00Z',
		held: 0,
		next_due: '2026-10-28T11:00:00Z'
	};

	it('shows the queue per delivery group', () => {
		const body = html(Notifications, {
			queue: {
				groups: [
					group,
					{
						...group,
						name: 'family',
						cadence: 'daily',
						next_digest: '2026-10-29T06:00:00Z',
						queued: 0,
						failed: 0,
						last_failure: null,
						held: 1,
						next_due: '2026-10-29T06:00:00Z'
					},
					{ ...group, name: 'other', cadence: 'hourly', queued: 0, next_due: null }
				],
				waiting: 3
			},
			now: NOW
		});
		expect(body).toContain('data-label="Group">Immediate</th>');
		expect(body).toContain('immediately');
		expect(body).toContain('(1 listing)');
		expect(body).toContain('data-result="failed">1</span>');
		expect(body).toContain('last failure 28 Oct 2026, 12:30');
		expect(body).toContain('with the next poll');
		expect(body).toContain('>family</th>');
		expect(body).toContain('daily digest');
		expect(body).toContain('Next digest:');
		expect(body).toContain('(in 18 hours)');
		expect(body).toContain('hourly');
		expect(body).toContain('3 listings with a notification waiting');
	});

	it('says when nothing is queued', () => {
		const body = html(Notifications, { queue: { groups: [], waiting: 0 }, now: NOW });
		expect(body).toContain('Nothing is queued.');
		expect(body).not.toContain('notification waiting');
	});
});

describe('events', () => {
	const data = {
		events: [
			event({ event: 'price_changed', details: { old: '24.99 USD', new: '19.99 USD' } })
		],
		filter: { event: ['sold_out'], q: 'ring', listingId: 12 },
		older: '?before=40',
		newest: '?q=ring',
		now: NOW
	};

	it('shows the events with the filter and links to more', () => {
		const body = html(Events, data);
		expect(body).toContain('<a href="/listings/1001">Silver ring</a>');
		expect(body).toContain('Price changed');
		expect(body).toContain('was: 24.99 USD, now: 19.99 USD');
		expect(body).toMatch(/value="sold_out" checked/);
		expect(body).toMatch(/value="new"(?! checked)/);
		expect(body).toContain('value="ring"');
		expect(body).toContain('value="12"');
		expect(body).toContain('<a href="?before=40">Older events →</a>');
		expect(body).toContain('<a href="?q=ring">← Newest events</a>');
		expect(body).toContain('<h2><time datetime="2026-10-28">Today</time></h2>');
		expect(body).toContain('<a href="/events">Reset</a>');
		expect(body).not.toContain('name="shop"');
	});

	it('groups the events by day and filters by shop', () => {
		const body = html(Events, {
			...data,
			...twoShops,
			shop: 2,
			events: [
				event({ id: 3, time: '2026-10-28T08:00:00Z' }),
				event({ id: 2, time: '2026-10-27T23:30:00Z' }),
				event({ id: 1, time: '2026-10-20T10:00:00Z', shop_id: null, shop_name: null })
			]
		});
		expect(body).toContain('>Today</time>');
		// 23:30 UTC is already the next day in Berlin
		expect(body).not.toContain('>Yesterday</time>');
		expect(body).toContain('<time datetime="2026-10-20">Tuesday, 20 October 2026</time>');
		expect(body).toContain('<option value="2" selected="">Shop 2</option>');
		expect(body).toContain('<a href="/events?shop=2">Reset</a>');
		expect(body).toContain('<a href="/listings/1001?shop=2">Silver ring</a>');
		// one shop is selected: no shop column
		expect(body).not.toContain('<th scope="col">Shop</th>');
	});

	it('names the shop of each event when showing all shops', () => {
		const body = html(Events, {
			...data,
			...twoShops,
			events: [
				event({ id: 2, time: '2026-10-27T10:00:00Z', shop_id: 2, shop_name: null }),
				event({ id: 1, time: '2026-10-27T09:00:00Z', shop_id: null, shop_name: null })
			]
		});
		expect(body).toContain('>Yesterday</time>');
		expect(body).toContain('<option value="" selected="">All shops</option>');
		expect(body).toContain('data-label="Shop">Shop 2</td>');
		expect(body).toContain('data-label="Shop"></td>');
	});

	it('says when nothing matches', () => {
		const body = html(Events, {
			...data,
			events: [],
			filter: { event: [], q: '' },
			older: null,
			newest: null
		});
		expect(body).toContain('No events match.');
		expect(body).not.toContain('Older events');
	});
});

describe('polls', () => {
	it('shows each poll with its result', () => {
		const body = html(Polls, {
			polls: [
				poll({ id: 3, error: 'Etsy is down', received: null, reported: null }),
				poll({ id: 2, complete: false, received: 3, reported: 5 }),
				poll({ id: 1, new: 1 })
			],
			older: '?before=1',
			newest: true
		});
		expect(body).toContain('data-result="failed">Failed</span>');
		expect(body).toContain('Etsy is down');
		expect(body).toContain('data-result="incomplete">Incomplete</span>');
		expect(body).toContain('3/5');
		expect(body).toContain('1 new');
		expect(body).toContain('No changes');
		expect(body).toContain('<a href="/polls">← Newest polls</a>');
		expect(body).toContain('<a href="?before=1">Older polls →</a>');
		expect(body).not.toContain('data-label="Shop"');
	});

	it('names the shop of each poll when showing all shops', () => {
		const body = html(Polls, {
			...twoShops,
			polls: [poll(), poll({ id: 2, shop_id: null, shop_name: null })],
			older: null,
			newest: false
		});
		expect(body).toContain('data-label="Shop">mabgraves</td>');
		expect(body).toContain('data-label="Shop"></td>');
	});

	it('keeps the selected shop', () => {
		const body = html(Polls, { ...twoShops, shop: 2, polls: [], older: null, newest: true });
		expect(body).toContain('<a href="/polls?shop=2">← Newest polls</a>');
	});

	it('says when there are none', () => {
		const body = html(Polls, { polls: [], older: null, newest: false });
		expect(body).toContain('No polls recorded.');
	});
});

describe('listings', () => {
	const sorts = ['newest', 'oldest', 'price_asc', 'price_desc', 'title', 'changed', 'stock'];
	const statuses = ['listed', 'missing', 'sold_out', 'gone', 'all'].map((name) => ({
		name,
		href: `?status=${name}`
	}));

	it('shows the listings as cards with their images', () => {
		const body = html(Listings, {
			...listingPage([
				storedListing(),
				storedListing({ status: 'sold_out', thumbnail_url: null }, 1002),
				storedListing(
					{ image_url: 'https://evil.example/x.jpg', status: 'archived' },
					1003
				),
				storedListing(
					{
						listing: {
							...storedListing().listing,
							listing_id: 1004,
							title: XSS,
							price: null,
							quantity: null
						}
					},
					1004
				)
			]),
			filter: { status: 'all', q: '', sort: 'price_asc' },
			sorts,
			statuses,
			more: true
		});
		// thumbnails with the large image for wide screens, loaded lazily from Etsy only
		expect(body).toContain(
			'srcset="https://i.etsystatic.com/1001/il_170x135.jpg 170w, https://i.etsystatic.com/1001/il_570xN.jpg 570w"'
		);
		expect(body).toContain('loading="lazy"');
		expect(body).toContain('src="https://i.etsystatic.com/1002/il_570xN.jpg"');
		expect(body).not.toContain('evil.example');
		expect(body).toContain('No image');
		expect(body).toContain('€24.99');
		expect(body).toContain('3 in stock');
		expect(body).toContain('<a href="/listings/1002">');
		expect(body).toContain('data-status="sold_out">Sold out</span>');
		// a status the UI doesn't know yet is shown as it is
		expect(body).toContain('data-status="archived">archived</span>');
		expect(body).not.toContain(XSS);
		// the tabs with the counts; "all" is the current one
		expect(body).toContain('In the shop <span class="muted">125</span>');
		expect(body).toMatch(/aria-current="page">All <span class="muted">130<\/span>/);
		// the order can be chosen
		expect(body).toContain('<option value="price_asc" selected="">Lowest price</option>');
		expect(body).toContain('<option value="stock">Most in stock</option>');
		expect(body).toContain('Only the first 4 are shown – search to narrow them down.');
	});

	it('says when nothing matches', () => {
		const body = html(Listings, {
			...listingPage([]),
			filter: { status: 'gone', q: 'x', sort: 'newest' },
			sorts,
			statuses,
			more: false
		});
		expect(body).toContain('No listings match.');
		expect(body).not.toContain('Only the first');
		expect(body).toContain('name="status" value="gone"');
		expect(body).not.toContain('name="shop"');
	});

	it('shows the shop of each listing when showing all shops', () => {
		const body = html(Listings, {
			...listingPage([
				storedListing(),
				storedListing({ shop_id: null, shop_name: null, status: 'gone' }, 1002),
				storedListing({ shop_id: null, shop_name: null }, 1003)
			]),
			...twoShops,
			filter: { status: 'all', q: '', sort: 'newest' },
			sorts,
			statuses,
			more: false
		});
		expect(body).toContain('<span class="tag shop">mabgraves</span>');
		expect(body.match(/class="tag shop"/g)).toHaveLength(1);
		expect(body).toContain('data-status="gone">Gone</span>');
	});

	it('keeps the selected shop in the search', () => {
		const body = html(Listings, {
			...listingPage([storedListing()]),
			...twoShops,
			shop: 2,
			filter: { status: 'listed', q: '', sort: 'newest' },
			sorts,
			statuses,
			more: false
		});
		expect(body).toContain('<input type="hidden" name="shop" value="2"/>');
		expect(body).toContain('<a href="/listings/1001?shop=2">');
		expect(body).not.toContain('class="tag shop"');
	});
});

describe('listing', () => {
	it('shows the listing, its state and its history', () => {
		const body = html(Listing, {
			listing: storedListing({
				status: 'sold_out',
				missing_since: '2026-10-27T08:00:00Z',
				sold_out_since: '2026-10-27T08:01:00Z',
				pending: 'restocked'
			}),
			events: [event({ event: 'sold_out' })],
			prices: [
				{
					time: '2026-10-01T10:00:00Z',
					price: { amount: 2999, divisor: 100, currency_code: 'EUR' }
				},
				{
					time: '2026-10-10T10:00:00Z',
					price: { amount: 2499, divisor: 100, currency_code: 'EUR' }
				}
			],
			now: NOW
		});
		expect(body).toContain('<h1>Item 1001</h1>');
		expect(body).toContain('<dt>Shop</dt> <dd>mabgraves</dd>');
		expect(body).toContain('<h2>Price history</h2>');
		expect(body).toContain('<title id="price-chart-title">Price history</title>');
		expect(body).toContain(
			'Prices since 1 Oct 2026: lowest €24.99, highest €29.99, now €24.99.'
		);
		expect(body).toContain('highest €29.99');
		expect(body).toContain('lowest €24.99');
		expect(body).toContain('<path class="line" d="M8 28H');
		expect(body).toContain('<table class="visually-hidden">');
		expect(body).not.toContain('style=');
		expect(body).toContain('src="https://i.etsystatic.com/1001/il_570xN.jpg"');
		expect(body).toContain(
			'href="https://www.etsy.com/listing/1001/item" rel="noopener noreferrer"'
		);
		expect(body).toContain('data-status="sold_out">Sold out</span>');
		expect(body).toContain('<dt>Sold out since</dt>');
		expect(body).toContain('<dt>Notified</dt>');
		expect(body).toContain('<dd>back in stock</dd>');
		expect(body).toContain('<dd>€24.99</dd>');
		expect(body).toContain('<dd>3</dd>');
	});

	it('leaves out unsafe links and images', () => {
		const unsafe = storedListing({
			image_url: 'http://i.etsystatic.com/1.jpg',
			filtered: true
		});
		unsafe.listing = {
			...unsafe.listing,
			url: 'javascript:alert(1)',
			price: null,
			quantity: null
		};
		const body = html(Listing, {
			listing: { ...unsafe, status: 'unknown', shop_id: null, shop_name: null },
			events: [],
			prices: [{ time: '2026-10-01T10:00:00Z', price: null }],
			now: NOW
		});
		expect(body).not.toContain('<dt>Shop</dt>');
		expect(body).not.toContain('Price history');
		expect(body).not.toContain('<img');
		expect(body).not.toContain('javascript:');
		expect(body).not.toContain('View on Etsy');
		expect(body).toContain('<dt>Filtered out</dt>');
		expect(body).toContain('data-status="unknown">unknown</span>');
		expect(body).not.toContain('<dt>Price</dt>');
	});
});

describe('price chart', () => {
	it('draws a single price as a flat line', () => {
		const body = html(Listing, {
			listing: storedListing(),
			events: [],
			prices: [
				{
					time: '2026-10-01T10:00:00Z',
					price: { amount: 2499, divisor: 100, currency_code: 'EUR' }
				}
			],
			now: NOW
		});
		expect(body).toContain('<path class="line" d="M8 80H592"');
		expect(body).toMatch(/<text class="label"[^>]*>\s*€24.99\s*<\/text>/);
		expect(body).not.toMatch(/<text[^>]*>\s*lowest/);
	});
});

describe('German', () => {
	it('translates the pages', () => {
		const body = html(Overview, {
			language: 'de',
			health: {
				status: 'ok',
				version: '2.0.0',
				schema_version: 6,
				last_poll: null,
				shops: []
			},
			cards: [{ info: shopInfo(), health: shopHealth(), newThisWeek: 1, moreNew: false }],
			events: [],
			now: NOW
		});
		expect(body).toContain('<h1>Übersicht</h1>');
		expect(body).toContain('28.10.2026, 12:00');
		expect(body).toContain('vor 1 Stunde');
		expect(body).toContain('OK – 125 Artikel im Shop');
		expect(body).toContain('alle 5 Minuten');
		expect(body).toContain('4.900 von 5.000');
		expect(body).toContain('Keine passenden Ereignisse.');
	});
});

describe('login', () => {
	it('explains how to create the first account', () => {
		const body = html(Login, { user: null, noUsers: true });
		expect(body).toContain('No account has been set up yet');
		expect(body).toContain('shop-notify-ui set-password admin');
		expect(body).not.toContain('<form');
	});

	it('shows an empty form at first', () => {
		const body = html(Login, { user: null, noUsers: false });
		expect(body).toMatch(/name="username"[^>]* value=""/);
		expect(body).not.toContain('role="alert"');
	});

	it('shows the form, keeping the username', () => {
		const body = html(Login, { user: null, noUsers: false }, { username: XSS, invalid: true });
		expect(body).toContain('<form method="POST">');
		expect(body).toContain('Wrong username or password.');
		expect(body).not.toContain(XSS);
		expect(body).toContain('autocomplete="current-password"');
	});

	it('says how long to wait after too many attempts', () => {
		const body = html(
			Login,
			{ user: null, noUsers: false },
			{ username: 'admin', minutes: 15 }
		);
		expect(body).toContain('Try again in 15 minutes.');
	});

	it('says when the server is not set up for sign-ins', () => {
		const body = html(Login, { user: null, noUsers: false }, { username: '', noAddress: true });
		expect(body).toContain('client address missing');
	});
});

describe('error page', () => {
	it.each([
		[404, 'This page doesn’t exist.'],
		[503, 'The history is not available right now'],
		[500, 'Something went wrong.']
	])('explains error %i', (status, text) => {
		state.page = { ...state.page, status, data: { language: 'en' } };
		const body = render(ErrorPage as never, {} as never).body;
		expect(body).toContain(`<h1>Error ${status}</h1>`);
		expect(body).toContain(text);
	});

	it('falls back to English without layout data', () => {
		state.page = { ...state.page, status: 404, data: {} };
		expect(render(ErrorPage as never, {} as never).body).toContain('This page doesn’t exist.');
	});
});
