import type { Actions, PageServerLoad } from "./$types";
import { fail, redirect } from "@sveltejs/kit";
import { api, ApiError } from "$lib/server/api";
import { can } from "$lib/caps";
import {
	ALL_CAPABILITIES,
	type AdminUser,
	type BulkCapabilitiesRequest,
	type BulkCapabilitiesResult,
	type Capability,
	type DirectoryEntry,
} from "$lib/types";

// Parse a comma-separated capabilities field (mirrors the row toggles) into known caps.
function parseCapabilities(raw: string): Capability[] {
	return raw
		.split(",")
		.map((c) => c.trim())
		.filter(Boolean)
		.filter((c): c is Capability => (ALL_CAPABILITIES as string[]).includes(c));
}

// Parse the bulk form (user_ids comma-separated, one capability, assign|revoke) into the
// request body, or null when an id is malformed or something is missing or unknown.
function parseBulk(form: FormData, dryRun: boolean): BulkCapabilitiesRequest | null {
	const raw = String(form.get("user_ids") ?? "")
		.split(",")
		.map((id) => id.trim())
		.filter(Boolean);
	const user_ids = raw.map(Number);
	// Any id that is not a positive integer refuses the whole request: silently dropping it
	// would change someone other than who was selected (or fewer people than confirmed).
	if (user_ids.some((id) => !Number.isInteger(id) || id <= 0)) return null;
	const [capability] = parseCapabilities(String(form.get("capability") ?? ""));
	const action = form.get("action");
	if (!user_ids.length || !capability || (action !== "assign" && action !== "revoke")) return null;
	return { user_ids, capability, action, dry_run: dryRun };
}

// Orders user reads against saves, for `UserManagementRow` and `BulkCapabilityDialog`. One clock for both, and in this
// process (the only thing that sees both ends of each API call): sub-millisecond, never steps
// back while running, and still comparable after a restart.
const now = () => performance.timeOrigin + performance.now();

// Admin-only. Anonymous → login; authenticated non-admins → concepts.
function guard(locals: App.Locals): void {
	if (!locals.user) redirect(303, "/login?redirectTo=/users");
	if (!can(locals.user, "can_admin")) redirect(303, "/concepts");
}

export const load: PageServerLoad = async ({ locals, fetch }) => {
	guard(locals);
	// Taken before the read: every save that finished earlier is included in `users`.
	const loadedAt = now();
	const users = await api<AdminUser[]>("/admin/users", { token: locals.token, fetch });
	return { users, loadedAt };
};

export const actions: Actions = {
	// Update one user's capabilities and/or active flag from the table row.
	update: async ({ request, locals, fetch }) => {
		guard(locals);
		const form = await request.formData();
		const userId = Number(form.get("user_id"));
		if (!userId) return fail(400, { error: "Missing user." });

		// Capabilities arrive as a comma-separated hidden field mirroring the row's toggles.
		const capabilities = parseCapabilities(String(form.get("capabilities") ?? ""));
		const is_active = form.get("is_active") === "true";

		try {
			const user = await api<AdminUser>(`/admin/users/${userId}`, {
				method: "PATCH",
				token: locals.token,
				body: { capabilities, is_active },
				fetch,
			});
			return { saved: { user, at: now() } };
		} catch (err) {
			if (err instanceof ApiError) return fail(err.status, { error: err.message, userId });
			throw err;
		}
	},

	// Search the LDAP directory (by uid or common name) to find someone to add proactively.
	search: async ({ request, locals, fetch }) => {
		guard(locals);
		const q = String((await request.formData()).get("q") ?? "").trim();
		if (!q) return { results: [] as DirectoryEntry[], q };
		try {
			const results = await api<DirectoryEntry[]>("/admin/directory", {
				token: locals.token,
				query: { q },
				fetch,
			});
			return { results, q };
		} catch (err) {
			if (err instanceof ApiError) return fail(err.status, { error: err.message, q });
			throw err;
		}
	},

	// Proactively add a directory user (by uid) with capabilities, before their first login.
	provision: async ({ request, locals, fetch }) => {
		guard(locals);
		const form = await request.formData();
		const username = String(form.get("username") ?? "").trim();
		if (!username) return fail(400, { error: "Missing username." });
		const capabilities = parseCapabilities(String(form.get("capabilities") ?? ""));

		try {
			await api("/admin/users", {
				method: "POST",
				token: locals.token,
				body: { username, capabilities },
				fetch,
			});
		} catch (err) {
			if (err instanceof ApiError) return fail(err.status, { error: err.message, username });
			throw err;
		}
		return { added: username };
	},

	// Bulk assign/revoke, without writing: the confirmation dialog shows these counts.
	bulkPreview: async ({ request, locals, fetch }) => {
		guard(locals);
		const body = parseBulk(await request.formData(), true);
		if (!body) return fail(400, { error: "Choose users, a capability and an action." });
		try {
			const preview = await api<BulkCapabilitiesResult>("/admin/users/bulk-capabilities", {
				method: "POST",
				token: locals.token,
				body,
				fetch,
			});
			return { preview };
		} catch (err) {
			if (err instanceof ApiError) return fail(err.status, { error: err.message });
			throw err;
		}
	},

	// Bulk assign/revoke for real: one all-or-nothing call; the page data reloads afterwards.
	bulk: async ({ request, locals, fetch }) => {
		guard(locals);
		const body = parseBulk(await request.formData(), false);
		if (!body) return fail(400, { error: "Choose users, a capability and an action." });
		try {
			const result = await api<BulkCapabilitiesResult>("/admin/users/bulk-capabilities", {
				method: "POST",
				token: locals.token,
				body,
				fetch,
			});
			return { bulk: { result: { ...result, users: [] as AdminUser[] }, at: now() } };
		} catch (err) {
			if (err instanceof ApiError) return fail(err.status, { error: err.message });
			throw err;
		}
	},
};
