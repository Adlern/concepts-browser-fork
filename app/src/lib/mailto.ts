// Pure helpers for the users page "Email selected" dialog: collect addresses, join them for
// copying, and build a `mailto:` link. No Svelte, no `$lib` imports, so a plain Node script
// can exercise it.

export type MailField = "to" | "bcc";
export type MailSeparator = "semicolon" | "comma" | "newline";

/** Above this many characters some mail clients and browsers truncate or drop a mailto link. */
export const MAILTO_SOFT_LIMIT = 1800;

const COPY_JOIN: Record<MailSeparator, string> = {
	semicolon: "; ",
	comma: ", ",
	newline: "\n",
};

export interface Recipient {
	id: number;
	name: string;
	email: string | null;
	active: boolean;
}

/** Split recipients into unique addresses (first occurrence wins, case-insensitive) and the
 *  people left out because they have no address. `inactive` names the deactivated users whose
 *  address is in. */
export function collectAddresses(people: readonly Recipient[]): {
	addresses: string[];
	missing: Recipient[];
	inactive: Recipient[];
} {
	const seen = new Set<string>();
	const addresses: string[] = [];
	const missing: Recipient[] = [];
	const inactive: Recipient[] = [];
	for (const p of people) {
		const email = p.email?.trim();
		if (!email) {
			missing.push(p);
			continue;
		}
		if (!p.active) inactive.push(p);
		const key = email.toLowerCase();
		if (seen.has(key)) continue;
		seen.add(key);
		addresses.push(email);
	}
	return { addresses, missing, inactive };
}

/** The text "Copy addresses" puts on the clipboard. */
export function joinForCopy(addresses: readonly string[], separator: MailSeparator): string {
	return addresses.join(COPY_JOIN[separator]);
}

/** Percent-encode one address for a mailto URL. `@` stays literal (RFC 6068 allows it, and
 *  some clients do not decode `%40`); everything else that is not URL-safe is encoded, so `&`,
 *  `?`, `#`, `,`, `;`, `%` and spaces inside an address cannot break the link. */
export function encodeAddress(address: string): string {
	return encodeURIComponent(address).replace(/%40/g, "@");
}

/** `mailto:` link with every address in To or Bcc, or null for "one per line" (copy only) and
 *  for an empty list. The separator stays literal: `;` for Outlook, `,` per RFC 6068. */
export function buildMailto(
	addresses: readonly string[],
	field: MailField,
	separator: MailSeparator,
): string | null {
	if (separator === "newline" || addresses.length === 0) return null;
	const list = addresses.map(encodeAddress).join(separator === "semicolon" ? ";" : ",");
	return field === "to" ? `mailto:${list}` : `mailto:?bcc=${list}`;
}
