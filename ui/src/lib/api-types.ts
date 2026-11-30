// Generated from docs/schema/api.schema.json by 'npm run api-types' - don't edit

/**
 * Responses of the read-only API, schema version 6
 */
export interface ShopNotifyAPI {
  [k: string]: unknown;
}
/**
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "Error".
 */
export interface Error {
  error: string;
}
/**
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "Event".
 */
export interface Event {
  id: number;
  listing_id: number;
  time: string;
  event: string;
  details: {
    [k: string]: unknown;
  };
  title: string;
  shop_id: number | null;
  shop_name: string | null;
}
/**
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "EventPage".
 */
export interface EventPage {
  events: Event[];
  next: number | null;
}
/**
 * The queued deliveries of a delivery group; target identities are never exposed.
 *
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "GroupQueue".
 */
export interface GroupQueue {
  name: string;
  cadence: string;
  next_digest: string | null;
  queued: number;
  listings: number;
  failed: number;
  last_failure: string | null;
  held: number;
  next_due: string | null;
}
/**
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "Health".
 */
export interface Health {
  status: string;
  version: string;
  schema_version: number;
  last_poll: Poll | null;
  interval: number | null;
  quota: Quota | null;
  shops: ShopHealth[];
  error?: string | null;
}
/**
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "Poll".
 */
export interface Poll {
  id: number;
  time: string;
  reported: number | null;
  received: number | null;
  complete: boolean | null;
  new: number;
  back: number;
  missing: number;
  gone: number;
  filtered: number;
  restocked: number;
  sold_out: number;
  error: string | null;
  shop_id: number | null;
  shop_name: string | null;
  interval: number | null;
  quota_limit: number | null;
  quota_remaining: number | null;
}
/**
 * Etsy's daily request quota for the API key, as reported in a poll.
 *
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "Quota".
 */
export interface Quota {
  limit: number;
  remaining: number;
  time: string;
}
/**
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "ShopHealth".
 */
export interface ShopHealth {
  shop_id: number;
  name: string | null;
  last_poll: string | null;
  last_success: string | null;
  error: string | null;
  interval: number | null;
  stale: boolean | null;
}
/**
 * Subset of an Etsy v3 ShopListing; only these fields are stored locally.
 *
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "Listing".
 */
export interface Listing {
  listing_id: number;
  title: string;
  url: string;
  last_modified_timestamp: number;
  state_timestamp?: number | null;
  created_timestamp?: number | null;
  original_creation_timestamp?: number | null;
  price?: Money | null;
  quantity?: number | null;
  image_url?: string | null;
}
/**
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "Money".
 */
export interface Money {
  amount: number;
  divisor: number;
  currency_code: string;
}
/**
 * Number of listings per status.
 *
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "ListingCounts".
 */
export interface ListingCounts {
  listed: number;
  missing: number;
  sold_out: number;
  gone: number;
}
/**
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "ListingDetail".
 */
export interface ListingDetail {
  listing: StoredListing;
  events: Event[];
  prices: PricePoint[];
}
/**
 * The latest state of a listing as recorded in the database.
 *
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "StoredListing".
 */
export interface StoredListing {
  listing: Listing;
  status: string;
  first_seen: string;
  last_seen: string;
  missing_since: string | null;
  gone_since: string | null;
  sold_out_since: string | null;
  notified: string | null;
  filtered: boolean;
  pending: string | null;
  image_url: string | null;
  thumbnail_url: string | null;
  shop_id: number | null;
  shop_name: string | null;
}
/**
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "PricePoint".
 */
export interface PricePoint {
  time: string;
  price: Money | null;
}
/**
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "ListingPage".
 */
export interface ListingPage {
  listings: StoredListing[];
  counts: ListingCounts;
  next: number | null;
}
/**
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "PollPage".
 */
export interface PollPage {
  polls: Poll[];
  next: number | null;
}
/**
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "Queue".
 */
export interface Queue {
  groups: GroupQueue[];
  waiting: number;
}
/**
 * The shop's own settings, without URLs or credentials.
 *
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "ShopConfig".
 */
export interface ShopConfig {
  notify: string[];
  filters: string[];
}
/**
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "ShopInfo".
 */
export interface ShopInfo {
  shop_id: number;
  name: string | null;
  active: boolean;
  config: ShopConfig;
  last_poll: Poll | null;
  last_success: string | null;
  counts: ListingCounts;
  pending: number;
}
/**
 * This interface was referenced by `ShopNotifyAPI`'s JSON-Schema
 * via the `definition` "ShopList".
 */
export interface ShopList {
  shops: ShopInfo[];
}
