// The name an MCP server is registered under in a client. No imports: tests/mcp_client_name_smoke.py
// runs this file with plain node.

/** Many clients name a tool `mcp__<server>__<tool>` and allow 64 characters for it. */
const TOOL_NAME_LIMIT = 64;
/** The longest tool name in api/mcp_server.py; the test fails when a longer one is added. */
export const LONGEST_TOOL_NAME = "get_concept_history";
export const CLIENT_NAME_MAX = TOOL_NAME_LIMIT - `mcp____${LONGEST_TOOL_NAME}`.length;

const FALLBACK = "concepts-browser";

/** Latin letters Unicode does not decompose. Same table as `_FOLD` in api/config.py. */
const FOLD: Record<string, string> = {
	ß: "ss",
	æ: "ae",
	œ: "oe",
	ø: "o",
	đ: "d",
	ð: "d",
	ł: "l",
	þ: "th",
	ı: "i",
};

/** `[a-z0-9-]` slug with accents folded first (`é` → `e`, `ß` → `ss`), as the API does. */
export function slug(text: string): string {
	return text
		.normalize("NFKD")
		.toLowerCase()
		.replace(/[ßæœøđðłþı]/g, (c) => FOLD[c])
		.replace(/\p{M}/gu, "")
		.replace(/[^a-z0-9]+/g, "-")
		.replace(/^-|-$/g, "");
}

/** A slug cut to `max` characters, at a dash unless that would lose more than half of it. */
function cut(text: string, max: number): string {
	if (text.length <= max) return text;
	const dash = text.lastIndexOf("-", max);
	return text.slice(0, dash >= max / 2 ? dash : max).replace(/-$/, "");
}

/** `<server>-<project>-<id8>`, at most `CLIENT_NAME_MAX` characters. id8, the first 8 hex
 *  characters of the project's UUID, is never shortened: it keeps projects apart whose names
 *  slug alike, to nothing (no Latin letters; the part is dropped), or are cut alike. When the
 *  names are too long, each gets half the room, plus what the other leaves unused. */
export function mcpClientName(serverName: string, projectName: string, projectId: string): string {
	const id = slug(projectId.replaceAll("-", "").slice(0, 8));
	const project = slug(projectName);
	const server = slug(serverName) || FALLBACK;

	let room = CLIENT_NAME_MAX - (id ? id.length + 1 : 0);
	if (project) room -= 1;
	const serverPart = cut(server, Math.max(Math.floor(room / 2), room - project.length));
	const projectPart = cut(project, room - serverPart.length);
	return [serverPart, projectPart, id].filter(Boolean).join("-");
}
