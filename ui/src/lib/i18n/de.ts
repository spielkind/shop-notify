import type { Messages } from './types.ts';

const plural = (n: number, one: string, other: string) =>
	`${n.toLocaleString('de-DE')} ${n === 1 ? one : other}`;

export const de: Messages = {
	locale: 'de-DE',
	appName: 'Shop Notify',

	nav: {
		overview: 'Übersicht',
		listings: 'Artikel',
		events: 'Ereignisse',
		polls: 'Abfragen',
		notifications: 'Benachrichtigungen',
		menu: 'Menü',
		main: 'Hauptnavigation',
		mobile: 'Navigation (Menü)',
		logout: 'Abmelden',
		signedInAs: (user) => `Angemeldet als ${user}`
	},

	shops: {
		label: 'Shop',
		all: 'Alle Shops',
		unnamed: (id) => `Shop ${id}`
	},

	footer: {
		versions: (ui, poller) =>
			poller && poller !== ui
				? `Shop Notify ${ui} (Web-Oberfläche), ${poller} (Poller)`
				: `Shop Notify ${ui}`
	},

	login: {
		title: 'Anmelden',
		username: 'Benutzername',
		password: 'Passwort',
		submit: 'Anmelden',
		invalid: 'Benutzername oder Passwort falsch.',
		tooManyAttempts: (minutes) =>
			`Zu viele Fehlversuche. Bitte in ${plural(minutes, 'Minute', 'Minuten')} erneut versuchen.`,
		noAddress:
			'Anmelden ist nicht möglich: Der Server ist nicht richtig eingerichtet (Client-Adresse fehlt).',
		noUsers: 'Es ist noch kein Konto eingerichtet. Ein Konto wird auf dem Server angelegt mit:',
		noUsersCommand: 'docker compose exec ui shop-notify-ui set-password admin'
	},

	overview: {
		title: 'Übersicht',
		lastPoll: 'Letzte Abfrage',
		noPollYet: 'Shop Notify hat den Shop noch nicht abgefragt.',
		pollOk: (received) => `OK – ${plural(received, 'Artikel', 'Artikel')} im Shop`,
		pollIncomplete: (received, reported) =>
			`Unvollständige Antwort von Etsy – ${received} von ${reported} Artikeln`,
		pollFailed: 'Fehlgeschlagen',
		listingsInShop: (n) => `${plural(n, 'Artikel', 'Artikel')} im Shop`,
		recentEvents: 'Neueste Ereignisse',
		allEvents: 'Alle Ereignisse',
		lastSuccess: 'Letzte erfolgreiche Abfrage',
		never: 'nie',
		newThisWeek: 'Neu in den letzten 7 Tagen',
		lastError: 'Letzter Fehler',
		stale: 'Seit Längerem keine erfolgreiche Abfrage – bitte den Poller prüfen.',
		notify: 'Empfänger-Tags',
		notifyUntagged: 'keine – nur Empfänger ohne Shop-Tags',
		filters: 'Eigene Filter',
		noFilters: 'keine – nur die globalen',
		pending: 'Wartende Benachrichtigungen',
		interval: 'Abfrageintervall',
		every: (duration) => `alle ${duration}`,
		everyOne: { minute: 'jede Minute', hour: 'stündlich', day: 'täglich' },
		quota: 'Verbleibende Etsy-Anfragen heute',
		quotaLeft: (remaining, limit) => `${remaining} von ${limit}`,
		notPolledYet: 'Noch nicht abgefragt.'
	},

	notifications: {
		title: 'Benachrichtigungen',
		intro: 'Noch zu sendende Benachrichtigungen je Zustellgruppe, für alle Shops. Die Empfänger selbst werden nicht angezeigt.',
		group: 'Zustellgruppe',
		immediate: 'Sofort',
		cadence: 'Versand',
		cadences: {
			immediate: 'sofort',
			daily: 'tägliche Zusammenfassung',
			weekly: 'wöchentliche Zusammenfassung'
		},
		nextDigest: 'Nächste Zusammenfassung',
		queued: 'In der Warteschlange',
		listings: (n) => plural(n, 'Artikel', 'Artikel'),
		failed: 'Fehlgeschlagen',
		lastFailure: (time) => `zuletzt ${time}`,
		held: 'Zurückgehalten',
		nextDue: 'Nächste Fälligkeit',
		nextPoll: 'mit der nächsten Abfrage',
		none: 'Nichts in der Warteschlange.',
		waiting: (n) =>
			`${plural(n, 'Artikel', 'Artikel')} mit wartender Benachrichtigung, noch für keinen Empfänger eingereiht.`
	},

	listings: {
		title: 'Artikel',
		status: 'Status',
		all: 'Alle',
		search: 'Titel enthält',
		apply: 'Anwenden',
		none: 'Keine passenden Artikel.',
		sort: 'Sortieren nach',
		sorts: {
			newest: 'Neueste zuerst',
			oldest: 'Älteste zuerst',
			price_asc: 'Niedrigster Preis',
			price_desc: 'Höchster Preis',
			title: 'Titel',
			changed: 'Zuletzt geändert',
			stock: 'Größter Bestand'
		},
		tooMany: (shown) => `Nur die ersten ${shown} werden angezeigt – die Suche grenzt sie ein.`,
		inStock: (n) => `${n} auf Lager`,
		noImage: 'Kein Bild'
	},

	events: {
		title: 'Ereignisse',
		filter: 'Filter',
		eventType: 'Ereignis',
		allTypes: 'Alle Ereignisse',
		search: 'Titel enthält',
		searchPlaceholder: 'z. B. Ring',
		listingId: 'Artikel-ID',
		apply: 'Anwenden',
		reset: 'Zurücksetzen',
		none: 'Keine passenden Ereignisse.',
		older: 'Ältere Ereignisse',
		newest: 'Neueste Ereignisse',
		today: 'Heute',
		yesterday: 'Gestern'
	},

	polls: {
		title: 'Abfragen',
		listings: 'Artikel',
		changes: 'Änderungen',
		result: 'Ergebnis',
		complete: 'Vollständig',
		incomplete: 'Unvollständig',
		failed: 'Fehlgeschlagen',
		noChanges: 'Keine Änderungen',
		none: 'Keine Abfragen aufgezeichnet.',
		older: 'Ältere Abfragen',
		newest: 'Neueste Abfragen'
	},

	listing: {
		title: (id) => `Artikel ${id}`,
		viewOnEtsy: 'Auf Etsy ansehen',
		price: 'Preis',
		quantity: 'Menge',
		firstSeen: 'Zuerst gesehen',
		lastSeen: 'Zuletzt gesehen',
		missingSince: 'Fehlt seit',
		goneSince: 'Weg seit',
		soldOutSince: 'Ausverkauft seit',
		notified: 'Benachrichtigt',
		filteredOut: 'Herausgefiltert',
		pending: 'Wartende Benachrichtigung',
		history: 'Verlauf',
		shop: 'Shop',
		priceHistory: 'Preisverlauf',
		chartDescription: (from, lowest, highest, current) =>
			`Preise seit ${from}: niedrigster ${lowest}, höchster ${highest}, aktuell ${current}.`,
		lowest: 'niedrigster',
		highest: 'höchster',
		since: 'Ab',
		noPrice: 'kein Preis',
		status: {
			listed: 'Im Shop',
			missing: 'Fehlt',
			sold_out: 'Ausverkauft',
			gone: 'Weg'
		}
	},

	columns: {
		time: 'Zeit',
		listing: 'Artikel',
		event: 'Ereignis',
		details: 'Details',
		shop: 'Shop'
	},

	event: {
		imported: 'Importiert',
		new: 'Neu',
		notified: 'Benachrichtigt',
		recorded: 'Erfasst',
		filtered: 'Herausgefiltert',
		missing: 'Fehlt',
		gone: 'Weg',
		back: 'Wieder im Shop',
		restocked: 'Wieder auf Lager',
		sold_out: 'Ausverkauft',
		inactive: 'Deaktiviert',
		expired: 'Abgelaufen',
		removed: 'Entfernt',
		low_stock: 'Geringer Bestand',
		price_changed: 'Preis geändert',
		title_changed: 'Titel geändert'
	},

	notice: {
		new: 'neu',
		restocked: 'wieder auf Lager',
		back: 'wieder im Shop',
		price_drop: 'Preissenkung',
		low_stock: 'geringer Bestand',
		price_rise: 'Preiserhöhung',
		sold_out: 'ausverkauft'
	},

	detail: {
		price: 'Preis',
		quantity: 'Menge',
		created: 'erstellt',
		renewed: 'erneuert',
		active_since: 'aktiv seit',
		modified: 'geändert',
		old: 'vorher',
		new: 'jetzt',
		since: 'zuletzt gesehen',
		seconds: 'fehlte für',
		last_seen: 'zuletzt gesehen',
		sold_out_since: 'ausverkauft seit',
		reason: 'Grund',
		kind: 'als'
	},

	count: {
		new: (n) => `${n} neu`,
		back: (n) => `${n} wieder im Shop`,
		missing: (n) => `${n} ${n === 1 ? 'fehlt' : 'fehlen'}`,
		gone: (n) => `${n} weg`,
		sold_out: (n) => `${n} ausverkauft`,
		restocked: (n) => `${n} wieder auf Lager`,
		filtered: (n) => `${n} herausgefiltert`
	},

	errors: {
		title: (status) => `Fehler ${status}`,
		notFound: 'Diese Seite gibt es nicht.',
		unavailable:
			'Der Verlauf ist gerade nicht verfügbar – Shop Notify startet vielleicht gerade oder aktualisiert seine Datenbank.',
		unexpected: 'Etwas ist schiefgelaufen.'
	}
};
