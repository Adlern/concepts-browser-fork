// The concepts table's view, remembered between visits.
//
// The URL is the table's state (see routes/concepts/+page.svelte), which makes a view shareable
// but also means a bare `/concepts` — a reload, the nav link, a taxonomy switch — starts from
// the defaults every time. So the last view the reader chose is kept in localStorage, the way
// mode-watcher keeps the theme, and written back into the URL when it arrives with no view of
// its own. A URL that does carry one always wins: a shared link shows what its sender saw.
import { conceptColumns } from "$lib/components/concept-table-columns";

/** localStorage key, named like mode-watcher's `mode-watcher-mode`. */
export const VIEW_STORAGE_KEY = "concepts-table-view";

/** The query params that make up a remembered view. The search box (`q`) is deliberately not
 *  one — a search is a question, not a preference — and neither are the taxonomy (a cookie)
 *  or the date lens (URL only, see lib/server/prefs.ts). */
const VIEW_PARAMS = [
	"sort",
	"dir",
	"cols",
	"status",
	"source",
	"type",
	"configured",
	"include_deprecated",
] as const;

export interface ConceptView {
	sort: string | null;
	dir: "asc" | "desc";
	/** Hideable columns shown; null for the default set. */
	cols: string[] | null;
	status: string[];
	source: string[];
	type: string[];
	configured: "all" | "configured" | "unconfigured";
	includeDeprecated: boolean;
}

/** The facet values the current table offers — what a remembered filter is checked against. */
export interface KnownFacets {
	status: string[];
	source: string[];
	type: string[];
}

/** True when a URL already says what to show, so nothing remembered may be laid over it. A
 *  search counts: restoring filters under someone's `?q=` link could hide what it found. */
export function hasView(params: URLSearchParams): boolean {
	return params.has("q") || VIEW_PARAMS.some((key) => params.has(key));
}

/** The view a query string describes. */
export function viewFromParams(params: URLSearchParams): ConceptView {
	const configured = params.get("configured");
	const cols = params.get("cols");
	return {
		sort: params.get("sort"),
		dir: params.get("dir") === "asc" ? "asc" : "desc",
		cols: cols === null ? null : cols.split(",").filter(Boolean),
		status: params.getAll("status"),
		source: params.getAll("source"),
		type: params.getAll("type"),
		configured: configured === "configured" || configured === "unconfigured" ? configured : "all",
		includeDeprecated: params.get("include_deprecated") === "true",
	};
}

/** Write a view onto a query string, leaving every other param (taxonomy, date) alone. */
export function applyView(view: ConceptView, params: URLSearchParams): void {
	for (const key of VIEW_PARAMS) params.delete(key);
	if (view.sort) {
		params.set("sort", view.sort);
		params.set("dir", view.dir);
	}
	if (view.cols) params.set("cols", view.cols.join(","));
	for (const v of view.status) params.append("status", v);
	for (const v of view.source) params.append("source", v);
	for (const v of view.type) params.append("type", v);
	if (view.configured !== "all") params.set("configured", view.configured);
	if (view.includeDeprecated) params.set("include_deprecated", "true");
}

function strings(value: unknown, allowed: readonly string[]): string[] {
	if (!Array.isArray(value)) return [];
	return [...new Set(value)].filter(
		(v): v is string => typeof v === "string" && allowed.includes(v),
	);
}

/**
 * Read what was stored back into a view. Whatever is in there was written by an older build, or
 * for a taxonomy with other sources, or by hand — so every field is checked on its own and
 * falls back to its default: a column that no longer exists, a sort key the API would refuse
 * or a filter value the table no longer offers (which would silently empty it) is dropped
 * without taking the rest of the view with it.
 */
export function parseView(raw: string | null, known: KnownFacets): ConceptView {
	let stored: Record<string, unknown> = {};
	try {
		const parsed: unknown = raw ? JSON.parse(raw) : null;
		if (parsed && typeof parsed === "object" && !Array.isArray(parsed)) {
			stored = parsed as Record<string, unknown>;
		}
	} catch {
		// Not JSON: nothing remembered.
	}
	const sortable = conceptColumns.filter((c) => c.sortable).map((c) => c.id as string);
	const hideable = conceptColumns.filter((c) => c.hideable).map((c) => c.id as string);
	const sort = typeof stored.sort === "string" && sortable.includes(stored.sort) ? stored.sort : null;
	const cols = strings(stored.cols, hideable);
	return {
		sort,
		dir: sort && stored.dir === "asc" ? "asc" : "desc",
		// An empty set is not a view the URL can express (`cols=` reads as the default), and a
		// stored list with nothing recognisable left in it should not blank the table either.
		cols: cols.length ? cols : null,
		status: strings(stored.status, known.status),
		source: strings(stored.source, known.source),
		type: strings(stored.type, known.type),
		configured:
			stored.configured === "configured" || stored.configured === "unconfigured"
				? stored.configured
				: "all",
		includeDeprecated: stored.includeDeprecated === true,
	};
}

/** The remembered view, or the defaults when there is none or storage is out of reach (the
 *  server, a browser with storage disabled). */
export function loadView(known: KnownFacets): ConceptView {
	let raw: string | null = null;
	try {
		raw = typeof localStorage === "undefined" ? null : localStorage.getItem(VIEW_STORAGE_KEY);
	} catch {
		// Storage blocked (private mode, a sandboxed frame): behave as if nothing was saved.
	}
	return parseView(raw, known);
}

/** Remember the view a query string describes. Failing to is not an error worth showing. */
export function saveView(params: URLSearchParams): void {
	try {
		if (typeof localStorage === "undefined") return;
		localStorage.setItem(VIEW_STORAGE_KEY, JSON.stringify(viewFromParams(params)));
	} catch {
		// Storage blocked or full: the view simply is not remembered.
	}
}
