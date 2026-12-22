import type { Actions, PageServerLoad } from "./$types";
import { fail, redirect } from "@sveltejs/kit";
import { api, ApiError } from "$lib/server/api";
import { can } from "$lib/caps";
import {
	ALL_CAPABILITIES,
	MCP_TOKEN_EXPIRY_OPTIONS_DAYS,
	type ApiKey,
	type ApiKeyCreated,
	type Capability,
	type McpInfo,
	type McpTokenCreate,
	type McpTokenCreated,
	type Project,
} from "$lib/types";

// Gated by create_api_key. Anonymous → login; users without the capability → concepts.
function guard(locals: App.Locals): void {
	if (!locals.user) redirect(303, "/login?redirectTo=/api-keys");
	if (!can(locals.user, "create_api_key")) redirect(303, "/concepts");
}

/** A project as the MCP token dialog offers it: only what the choice needs. */
interface McpProjectOption {
	id: string;
	name: string;
	/** False: the project has not accepted the current licence, so a token for it is refused. */
	usable: boolean;
}

/** The MCP section's data, or null when MCP is off for this reader (or its API failed: the
 *  page then simply shows no MCP section rather than an error over the API keys). */
async function loadMcp(
	locals: App.Locals,
	fetch: typeof globalThis.fetch,
): Promise<{ info: McpInfo; projects: McpProjectOption[] } | null> {
	if (!locals.user?.mcp_enabled) return null;
	try {
		const [info, projects] = await Promise.all([
			api<McpInfo>("/api-keys/mcp", { token: locals.token, fetch }),
			api<Project[]>("/projects", { token: locals.token, fetch }),
		]);
		if (!info.enabled) return null;
		return {
			info,
			// `/projects` already leaves out deleted ones; completed projects stay usable.
			projects: projects
				.filter((p) => p.status !== "deleted")
				.map((p) => ({ id: p.id, name: p.name, usable: p.license_ok })),
		};
	} catch (err) {
		if (err instanceof ApiError) {
			console.error(`api-keys: MCP section unavailable (${err.status})`);
			return null;
		}
		throw err;
	}
}

export const load: PageServerLoad = async ({ locals, fetch }) => {
	guard(locals);
	const [keys, mcp] = await Promise.all([
		api<ApiKey[]>("/api-keys", { token: locals.token, fetch }),
		loadMcp(locals, fetch),
	]);
	// Only admins choose scopes; everyone else gets read-only keys. `create_api_key` is never a
	// scope (a key must not mint more keys), so it's excluded from the choices.
	const isAdmin = can(locals.user, "can_admin");
	const grantableScopes = isAdmin
		? ALL_CAPABILITIES.filter((c) => c !== "create_api_key")
		: [];
	return { keys, grantableScopes, isAdmin, mcp };
};

export const actions: Actions = {
	// Mint a key; the plaintext comes back once and is surfaced to the page.
	create: async ({ request, locals, fetch }) => {
		guard(locals);
		const form = await request.formData();
		const name = String(form.get("name") ?? "").trim();
		if (!name) return fail(400, { error: "Give the key a name." });

		const scopes = String(form.get("scopes") ?? "")
			.split(",")
			.map((s) => s.trim())
			.filter(Boolean)
			.filter((s): s is Capability => (ALL_CAPABILITIES as string[]).includes(s));

		const daysRaw = String(form.get("expires_in_days") ?? "").trim();
		const expires_in_days = daysRaw ? Number(daysRaw) : null;

		try {
			const created = await api<ApiKeyCreated>("/api-keys", {
				method: "POST",
				token: locals.token,
				body: { name, scopes, expires_in_days },
				fetch,
			});
			// Return the secret so the page can show it once; it is never fetchable again.
			return { created };
		} catch (err) {
			if (err instanceof ApiError) return fail(err.status, { error: err.message });
			throw err;
		}
	},

	// Mint an MCP token for one project; plaintext and server URL come back once.
	createMcp: async ({ request, locals, fetch }) => {
		guard(locals);
		if (!locals.user?.mcp_enabled) return fail(404, { error: "MCP is not enabled." });
		const form = await request.formData();
		const name = String(form.get("name") ?? "").trim();
		if (!name) return fail(400, { error: "Give the token a name." });
		if (name.length > 128) return fail(400, { error: "The name is too long (128 characters at most)." });
		const project_id = String(form.get("project_id") ?? "").trim();
		if (!project_id) return fail(400, { error: "Choose a project." });
		const expires_in_days = Number(form.get("expires_in_days"));
		if (!(MCP_TOKEN_EXPIRY_OPTIONS_DAYS as readonly number[]).includes(expires_in_days))
			return fail(400, { error: "Choose an expiry." });

		const body: McpTokenCreate = { name, project_id, expires_in_days };
		try {
			const mcpCreated = await api<McpTokenCreated>("/api-keys/mcp", {
				method: "POST",
				token: locals.token,
				body,
				fetch,
			});
			// Shown once with the setup snippets; never fetchable again.
			return { mcpCreated };
		} catch (err) {
			if (err instanceof ApiError) return fail(err.status, { error: err.message });
			throw err;
		}
	},

	// Revoke a key or an MCP token (`DELETE /api-keys/{id}` handles both). Immediate: the next request with it is rejected.
	revoke: async ({ request, locals, fetch }) => {
		guard(locals);
		const keyId = Number((await request.formData()).get("key_id"));
		if (!keyId) return fail(400, { error: "Missing key." });
		try {
			await api(`/api-keys/${keyId}`, { method: "DELETE", token: locals.token, fetch });
		} catch (err) {
			if (err instanceof ApiError) return fail(err.status, { error: err.message });
			throw err;
		}
		return { revoked: keyId };
	},
};
