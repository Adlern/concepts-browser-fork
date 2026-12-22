/* A concept's documentation as it comes from the docs repository: free Markdown, parsed here
 * into the nodes $lib/components/docs/Markdown.svelte renders.
 *
 * Unlike the user guide it is written by anyone who may propose a change, and about data: so
 * no directives (`:name` is just text), only web and mail links and those to other files of the
 * repository, and whatever the
 * renderer has no component for is kept as text instead of vanishing. */

import { fromMarkdown } from "mdast-util-from-markdown";
import { gfm } from "micromark-extension-gfm";
import { gfmFromMarkdown } from "mdast-util-gfm";
import type { Definition, PhrasingContent, RootContent } from "mdast";
import type { DocNode } from "$lib/docs/types";

/** `urine_output.md`, but not `README.md`: a name without any lowercase letter is no concept. */
const CONCEPT_FILE = /^(?:\.\/)?(?=[A-Z0-9_]*[a-z])([A-Za-z0-9_]+)\.md(?:#.*)?$/;

export function conceptMarkdown(
	markdown: string,
	fileUrl: string | null,
	taxonomy: string,
): DocNode[] {
	const definitions = new Map<string, Definition>();
	try {
		const tree = fromMarkdown(markdown, {
			extensions: [gfm()],
			mdastExtensions: [gfmFromMarkdown()],
		});
		collect(tree.children);
		return tree.children.flatMap((n) => convert(n));
	} catch {
		// Absurdly deep nesting overflows the stack; the page must still show the concept.
		return [{ type: "code", value: markdown }];
	}

	function collect(nodes: readonly RootContent[]) {
		for (const n of nodes) {
			if (n.type === "definition") {
				if (!definitions.has(n.identifier)) definitions.set(n.identifier, n); // first one wins
			} else if ("children" in n) collect(n.children as RootContent[]);
		}
	}

	/** Another concept's file opens that concept; other relative links resolve on GitHub. */
	function target(url: string): string | null {
		if (url.startsWith("#")) return null; // headings carry no anchors in the card
		const file = CONCEPT_FILE.exec(url);
		if (file) return `/concepts/tax/${encodeURIComponent(taxonomy)}/${file[1]}`;
		try {
			// "/x" means the repository's root, as on GitHub, not github.com's.
			const repo = /^https:\/\/github\.com\/[^/]+\/[^/]+(?=\/blob\/)/.exec(fileUrl ?? "")?.[0];
			const rooted = repo && /^\/(?!\/)/.test(url) ? `${repo}/blob/HEAD${url}` : url;
			const abs = new URL(rooted, fileUrl ?? undefined);
			return ["http:", "https:", "mailto:"].includes(abs.protocol) ? abs.href : null;
		} catch {
			return null;
		}
	}

	function link(url: string, children: PhrasingContent[]): PhrasingContent[] {
		const href = target(url);
		return href ? [{ type: "link", url: href, children } as PhrasingContent] : children;
	}

	function image(url: string | undefined, label: string, inLink: boolean): PhrasingContent[] {
		const text: PhrasingContent[] = [{ type: "text", value: label }];
		return url && !inLink ? link(url, text) : text;
	}

	function convert(n: RootContent, inLink = false): RootContent[] {
		const kids = (within = inLink) =>
			(n as { children: RootContent[] }).children.flatMap((c) => convert(c, within));
		switch (n.type) {
			case "definition":
				return [];
			case "link":
				return link(n.url, kids(true) as PhrasingContent[]);
			case "linkReference": {
				const def = definitions.get(n.identifier);
				return def ? link(def.url, kids(true) as PhrasingContent[]) : kids();
			}
			// Linked, not embedded: an image in a private repository would not load here.
			case "image":
				return image(n.url, n.alt || n.url, inLink);
			case "imageReference":
				return image(definitions.get(n.identifier)?.url, n.alt || n.identifier, inLink);
			case "listItem": {
				const children = kids();
				const first = children[0];
				if (n.checked != null) {
					const box: PhrasingContent = { type: "text", value: n.checked ? "☑ " : "☐ " };
					if (first?.type === "paragraph") first.children.unshift(box);
					else children.unshift({ type: "paragraph", children: [box] });
				}
				const { position: _position, ...rest } = n;
				return [{ ...rest, children } as RootContent];
			}
			case "html":
				if (n.value.startsWith("<!--") && !n.value.replace(/<!--[\s\S]*?-->/g, "").trim()) return [];
				if (/^<br\s*\/?>$/i.test(n.value)) return [{ type: "break" }];
				return [{ type: "text", value: n.value }];
			case "footnoteReference":
				return [{ type: "text", value: `[${n.label ?? n.identifier}]` }];
			case "footnoteDefinition":
				return [
					{
						type: "paragraph",
						children: [{ type: "text", value: `[${n.label ?? n.identifier}]` }],
					},
					...kids(),
				];
			default: {
				const { position: _position, ...rest } = n;
				return [("children" in n ? { ...rest, children: kids() } : rest) as RootContent];
			}
		}
	}
}
