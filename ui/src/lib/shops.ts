import type { Messages } from './i18n/types.ts';

/** The name of a shop, or "Shop 123" for a shop configured by ID only; null without a shop. */
export function shopName(
	t: Messages,
	shop: { shop_id: number | null; name?: string | null; shop_name?: string | null }
): string | null {
	const name = shop.name ?? shop.shop_name ?? null;
	if (name) {
		return name;
	}
	return shop.shop_id === null ? null : t.shops.unnamed(shop.shop_id);
}

/** ``href`` (a path, maybe with a query) with the selected shop added, if there is one. */
export function withShop(href: string, shop: number | null): string {
	if (shop === null) {
		return href;
	}
	return `${href}${href.includes('?') ? '&' : '?'}shop=${shop}`;
}
