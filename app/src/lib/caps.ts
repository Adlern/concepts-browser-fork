import { ALL_CAPABILITIES, type Capability, type User } from "$lib/types";

// The incremental capability chain, weakest first — mirrors `security.CAPABILITY_CHAIN`
// (api/security.py). Holding one entails every capability to its left: an editor can read
// what they edit, a publisher can review what they release. Everything outside the chain
// (`create_api_key`, `add_project`) is an independent flag, and `can_admin` implies the lot.
export const CAPABILITY_CHAIN = [
	"can_read",
	"can_read_detail",
	"can_edit",
	"can_publish",
] as const satisfies readonly Capability[];

/** Does `caps` cover `capability`, directly or by entailment? The one place the UI resolves
 *  the hierarchy — mirrors `deps.has_capability`, which enforces it authoritatively. */
export function hasCapability(
	caps: readonly Capability[] | readonly string[] | null | undefined,
	capability: Capability,
): boolean {
	const held = caps ?? [];
	if (held.includes("can_admin")) return true;
	if (held.includes(capability)) return true;
	const rank = (CAPABILITY_CHAIN as readonly string[]).indexOf(capability);
	if (rank < 0) return false; // outside the chain: nothing implies it but can_admin
	return held.some((c) => (CAPABILITY_CHAIN as readonly string[]).indexOf(c) > rank);
}

/** Position of the strongest chain capability in `caps`, or -1 when it holds none. Mirrors the
 *  `highest` computation in `security.expand_capabilities`. */
export function highestChainRank(caps: readonly Capability[] | readonly string[]): number {
	return Math.max(
		-1,
		...caps.map((c) => (CAPABILITY_CHAIN as readonly string[]).indexOf(c as string)),
	);
}

/** `caps` with everything it entails filled in, in `ALL_CAPABILITIES` order: `can_admin` grants
 *  the lot, and a chain capability grants the lesser ones. Mirrors
 *  `security.expand_capabilities`.
 *
 *  Used where an explicit set has to match what is displayed — the user-management table shows
 *  implied capabilities ticked, and stores them ticked. Grants stay equivalent either way,
 *  since `deps.has_capability` resolves the hierarchy at evaluation time regardless. */
export function expandCapabilities(caps: readonly Capability[]): Capability[] {
	if (caps.includes("can_admin")) return [...ALL_CAPABILITIES];
	const held = new Set<string>(caps);
	const highest = highestChainRank(caps);
	for (const c of CAPABILITY_CHAIN.slice(0, highest + 1)) held.add(c);
	return ALL_CAPABILITIES.filter((c) => held.has(c));
}

/** `hasCapability` for a signed-in user (null when signed out). */
export function can(user: User | null | undefined, capability: Capability): boolean {
	if (!user) return false;
	return hasCapability(user.capabilities, capability);
}

/** Short display names, one per capability (column headers, toggles, bulk dialogs). */
export const CAP_LABELS: Record<Capability, string> = {
	can_read: "Read",
	can_read_detail: "Read code",
	can_edit: "Edit",
	can_publish: "Publish",
	create_api_key: "API keys",
	add_project: "Add projects",
	can_admin: "Admin",
};

/** One-line explanations, shown as tooltips on the user-management column headers. */
export const CAP_DESCRIPTIONS: Record<Capability, string> = {
	can_read: "See concepts and their definitions. Granting it approves a pending account.",
	can_read_detail: "Also see what a concept computes: Python snippets and data-file contents. Includes Read.",
	can_edit: "Write concept drafts. Includes Read and Read code.",
	can_publish: "Publish drafts and upload data files. Includes Read, Read code and Edit.",
	create_api_key: "Mint personal API keys for external clients.",
	add_project: "Create projects in the project register.",
	can_admin: "Manage users and their keys. Implies every other capability.",
};

/** Chain capabilities weaker than `capability` (empty outside the chain). An assign of
 *  `capability` grants these too. */
export function weakerChain(capability: Capability): Capability[] {
	const rank = (CAPABILITY_CHAIN as readonly string[]).indexOf(capability);
	return rank > 0 ? [...CAPABILITY_CHAIN.slice(0, rank)] : [];
}

/** Chain capabilities stronger than `capability` (empty outside the chain). A revoke of
 *  `capability` removes these too: nobody may hold a stronger link without the weaker one. */
export function strongerChain(capability: Capability): Capability[] {
	const rank = (CAPABILITY_CHAIN as readonly string[]).indexOf(capability);
	return rank >= 0 ? [...CAPABILITY_CHAIN.slice(rank + 1)] : [];
}
