/** Colours for the short MCP setup snippets. The editor's Monaco would load megabytes for a few
 *  lines, and its output cannot wrap at spaces. The parts always join back to the input. */

export type SnippetLang = "shell" | "toml" | "json";
export type SnippetToken = "command" | "flag" | "key" | "section" | "string";
export interface SnippetPart {
	text: string;
	token?: SnippetToken;
}

// One named group per token; the first that matches at a position wins.
const RULES: Record<SnippetLang, RegExp> = {
	shell: /(?<string>"[^"]*"|'[^']*')|(?<flag>(?<=\s)--?[a-z][\w-]*)|(?<command>^[\w-]+)/gm,
	toml: /(?<section>^\[[^\]\n]*\])|(?<string>"(?:\\.|[^"\\])*")|(?<key>[\w-]+(?=\s*=))/gm,
	json: /(?<key>"(?:\\.|[^"\\])*"(?=\s*:))|(?<string>"(?:\\.|[^"\\])*")/g,
};

export function highlightSnippet(code: string, lang: SnippetLang): SnippetPart[] {
	const parts: SnippetPart[] = [];
	let end = 0;
	for (const m of code.matchAll(RULES[lang])) {
		if (m.index > end) parts.push({ text: code.slice(end, m.index) });
		const token = Object.entries(m.groups ?? {}).find(([, v]) => v !== undefined)?.[0];
		parts.push({ text: m[0], token: token as SnippetToken });
		end = m.index + m[0].length;
	}
	if (end < code.length) parts.push({ text: code.slice(end) });
	return parts;
}
