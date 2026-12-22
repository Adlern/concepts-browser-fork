<script lang="ts">
	import { toast } from "svelte-sonner";
	import { RadioGroup } from "bits-ui";
	import * as Dialog from "$lib/components/ui/dialog";
	import { Button } from "$lib/components/ui/button";
	import { Textarea } from "$lib/components/ui/textarea";
	import CopyIcon from "@lucide/svelte/icons/copy";
	import MailIcon from "@lucide/svelte/icons/mail";
	import TriangleAlertIcon from "@lucide/svelte/icons/triangle-alert";
	import {
		buildMailto,
		collectAddresses,
		joinForCopy,
		MAILTO_SOFT_LIMIT,
		type MailField,
		type MailSeparator,
		type Recipient,
	} from "$lib/mailto";

	let {
		open = $bindable(false),
		recipients,
	}: {
		open?: boolean;
		recipients: Recipient[];
	} = $props();

	const STORAGE_KEY = "users.emailDialog";
	const FIELDS: { value: MailField; label: string }[] = [
		{ value: "bcc", label: "Bcc" },
		{ value: "to", label: "To" },
	];
	const SEPARATORS: { value: MailSeparator; label: string; hint: string }[] = [
		{ value: "semicolon", label: "Semicolon", hint: "Outlook" },
		{ value: "comma", label: "Comma", hint: "other mail apps" },
		{ value: "newline", label: "One per line", hint: "copy only" },
	];

	function loadPrefs(): { field: MailField; separator: MailSeparator } {
		const fallback = { field: "bcc" as MailField, separator: "semicolon" as MailSeparator };
		if (typeof localStorage === "undefined") return fallback;
		try {
			const saved = JSON.parse(localStorage.getItem(STORAGE_KEY) ?? "{}");
			return {
				field: FIELDS.some((f) => f.value === saved.field) ? saved.field : fallback.field,
				separator: SEPARATORS.some((s) => s.value === saved.separator)
					? saved.separator
					: fallback.separator,
			};
		} catch {
			return fallback;
		}
	}

	const initial = loadPrefs();
	let field = $state<MailField>(initial.field);
	let separator = $state<MailSeparator>(initial.separator);

	function remember() {
		try {
			localStorage.setItem(STORAGE_KEY, JSON.stringify({ field, separator }));
		} catch {
			// Private mode or storage full: the choice just is not remembered.
		}
	}

	const collected = $derived(collectAddresses(recipients));
	const copyText = $derived(joinForCopy(collected.addresses, separator));
	const mailto = $derived(buildMailto(collected.addresses, field, separator));
	const tooLong = $derived(mailto !== null && mailto.length > MAILTO_SOFT_LIMIT);

	async function copy() {
		try {
			await navigator.clipboard.writeText(copyText);
			const n = collected.addresses.length;
			toast.success(`Copied ${n} address${n === 1 ? "" : "es"}`);
		} catch {
			toast.error("Could not copy. Select the text and copy it by hand.");
		}
	}

	function openMailApp() {
		if (mailto) window.location.href = mailto;
	}
</script>

<!-- Segmented single choice on the bits-ui RadioGroup: real radio semantics, roving focus and
     arrow-key navigation. Hints are shown as visible small text under each option. -->
{#snippet segmented(
	id: string,
	legend: string,
	options: { value: string; label: string; hint?: string }[],
	current: string,
	choose: (v: string) => void,
)}
	<div class="flex flex-col gap-1.5">
		<span id={id} class="text-sm font-medium">{legend}</span>
		<RadioGroup.Root
			value={current}
			onValueChange={(v) => v && choose(v)}
			orientation="horizontal"
			loop
			aria-labelledby={id}
			class="bg-muted inline-flex w-fit flex-wrap gap-1 rounded-lg p-1"
		>
			{#each options as o (o.value)}
				<RadioGroup.Item
					value={o.value}
					class="text-muted-foreground hover:text-foreground focus-visible:ring-ring/50 data-[state=checked]:bg-background data-[state=checked]:text-foreground flex flex-col items-center rounded-md px-3 py-1 text-sm leading-tight transition-colors outline-none focus-visible:ring-3 data-[state=checked]:shadow-sm"
				>
					<span>{o.label}</span>
					{#if o.hint}
						<span class="text-muted-foreground text-[10px] leading-tight">{o.hint}</span>
					{/if}
				</RadioGroup.Item>
			{/each}
		</RadioGroup.Root>
	</div>
{/snippet}

<Dialog.Root bind:open>
	<Dialog.Content class="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-lg">
		<Dialog.Header>
			<Dialog.Title>Email selected users</Dialog.Title>
			<Dialog.Description>
				{collected.addresses.length} address{collected.addresses.length === 1 ? "" : "es"} from
				{recipients.length} selected user{recipients.length === 1 ? "" : "s"}. Open them in your
				mail app, or copy them.
			</Dialog.Description>
		</Dialog.Header>

		<div class="flex flex-col gap-4">
			<div class="flex flex-wrap gap-x-6 gap-y-3">
				{@render segmented("email-field", "Put addresses in", FIELDS, field, (v) => {
					field = v as MailField;
					remember();
				})}
				{@render segmented("email-separator", "Separate with", SEPARATORS, separator, (v) => {
					separator = v as MailSeparator;
					remember();
				})}
			</div>

			<Textarea
				readonly
				value={copyText}
				rows={separator === "newline" ? 6 : 4}
				aria-label="Addresses"
				class="max-h-48 font-mono text-xs"
				placeholder="No addresses"
				onfocus={(e) => e.currentTarget.select()}
			/>

			{#if separator === "newline"}
				<p class="text-muted-foreground text-xs">
					One address per line pastes into most mail apps' address fields; it cannot be
					opened as a link.
				</p>
			{/if}

			{#if tooLong}
				<div
					class="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900 dark:border-amber-700 dark:bg-amber-950/40 dark:text-amber-200"
				>
					<TriangleAlertIcon class="mt-0.5 size-4 shrink-0" />
					<span>
						The mail link is {mailto?.length.toLocaleString("en")} characters long. Some mail apps
						cut links over {MAILTO_SOFT_LIMIT.toLocaleString("en")} characters, so addresses may go
						missing. Copy the addresses instead.
					</span>
				</div>
			{/if}

			{#if collected.inactive.length}
				<p class="text-muted-foreground max-h-24 overflow-y-auto text-xs">
					Includes {collected.inactive.length} inactive user{collected.inactive.length === 1
						? ""
						: "s"}: {collected.inactive.map((r) => r.name).join(", ")}
				</p>
			{/if}

			{#if collected.missing.length}
				<div class="bg-muted/50 rounded-md p-3 text-xs">
					<span class="font-medium">
						Not included (no email), {collected.missing.length}:
					</span>
					<span class="text-muted-foreground">
						{collected.missing.map((r) => r.name).join(", ")}
					</span>
				</div>
			{/if}
		</div>

		<Dialog.Footer class="gap-2">
			<Button variant="outline" onclick={copy} disabled={!collected.addresses.length}>
				<CopyIcon class="size-4" />
				Copy addresses
			</Button>
			<Button onclick={openMailApp} disabled={!mailto}>
				<MailIcon class="size-4" />
				Open in mail app
			</Button>
		</Dialog.Footer>
	</Dialog.Content>
</Dialog.Root>
