import type { RequestHandler } from "./$types";
import { error, json } from "@sveltejs/kit";
import { api, ApiError } from "$lib/server/api";
import { can } from "$lib/caps";
import type { SuggestionStart } from "$lib/types";

// The text a suggestion starts from: the file as it is in the docs repository right now, which
// can be newer than what the page shows. Fetched when the dialog opens, since it asks GitHub.
export const GET: RequestHandler = async ({ params, locals, fetch }) => {
	if (!locals.user) error(401, "Not signed in");
	if (!can(locals.user, "can_read")) error(403, "Reading requires the read capability.");
	try {
		const start = await api<SuggestionStart>(
			`/concept/id/${encodeURIComponent(params.id)}/documentation/suggestion`,
			{ token: locals.token, fetch },
		);
		return json(start, { headers: { "cache-control": "no-store" } });
	} catch (err) {
		if (err instanceof ApiError) error([403, 404, 409, 429].includes(err.status) ? err.status : 502, err.message);
		throw err;
	}
};
