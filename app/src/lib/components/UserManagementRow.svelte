<script lang="ts" module>
	import type { AdminUser, Capability } from "$lib/types";

	/** One row's own save: the optimistic values while it is in flight, and the user as the
	 * server returned it from the last successful one, with the server time it finished. */
	export interface RowSave {
		pending?: { caps: Capability[]; active: boolean };
		saved?: { user: AdminUser; at: number };
	}
</script>

<script lang="ts">
	import { enhance } from "$app/forms";
	import { tick } from "svelte";
	import { toast } from "svelte-sonner";
	import * as Table from "$lib/components/ui/table";
	import { Badge } from "$lib/components/ui/badge";
	import { Checkbox } from "$lib/components/ui/checkbox";
	import { Switch } from "$lib/components/ui/switch";
	import ClockIcon from "@lucide/svelte/icons/clock";
	import LoaderIcon from "@lucide/svelte/icons/loader-circle";
	import {
		CAP_LABELS,
		CAPABILITY_CHAIN,
		expandCapabilities,
		highestChainRank,
	} from "$lib/caps";
	import { ALL_CAPABILITIES } from "$lib/types";
	import type { SvelteMap } from "svelte/reactivity";

	let {
		user: loaded,
		loadedAt,
		saves,
		isSelf = false,
		selected = false,
		onSelectedChange,
	}: {
		/** The user as of the last applied page load. */
		user: AdminUser;
		/** Server time at which that load started reading. */
		loadedAt: number;
		/** Row saves by user id. Owned by the page, so they outlive a row the search hides. */
		saves: SvelteMap<number, RowSave>;
		isSelf?: boolean;
		selected?: boolean;
		onSelectedChange?: (selected: boolean) => void;
	} = $props();

	const save = $derived(saves.get(loaded.id));

	// The server state: the page load, unless it started reading before this row's last save had
	// finished. Such a load may predate the save, and SvelteKit does not promise that the reload
	// after a save is the next one applied (another one can supersede, batch or outrun it). Any
	// load started later includes the save and wins again, so newer changes always show.
	const user = $derived(save?.saved && save.saved.at >= loadedAt ? save.saved.user : loaded);
	const name = $derived(user.display_name ?? user.username);

	// What the row shows: its optimistic values while a save is in flight, else the server state.
	const caps = $derived<Capability[]>(save?.pending?.caps ?? user.capabilities);
	const active = $derived(save?.pending?.active ?? user.is_active);
	const saving = $derived(save?.pending !== undefined);
	let form: HTMLFormElement;

	// Select and user cells stay put when the table scrolls sideways (phones). Opaque page
	// background with the row tint painted over it.
	const STICKY =
		"bg-background sticky z-[1] bg-[linear-gradient(var(--row-tint),var(--row-tint))]";

	const isAdmin = $derived(caps.includes("can_admin"));
	const strongest = $derived(highestChainRank(caps));
	const rank = (c: Capability) => (CAPABILITY_CHAIN as readonly string[]).indexOf(c);
	// Which held capability entails `c`, if any — `can_admin` entails every other one, and a chain
	// capability entails the weaker ones to its left. An entailed box is ticked and locked:
	// revoking it on its own would narrow nothing. Null means the box is the admin's to choose.
	const impliedBy = (c: Capability): string | null => {
		if (isAdmin) return c === "can_admin" ? null : CAP_LABELS.can_admin;
		return rank(c) >= 0 && rank(c) < strongest ? CAP_LABELS[CAPABILITY_CHAIN[strongest]] : null;
	};

	// Post the row's form with the new state. `tick()` first so the hidden inputs carry it.
	async function submit(next: { caps?: Capability[]; active?: boolean }) {
		if (saving) return; // one save per row at a time (controls are disabled meanwhile)
		saves.set(user.id, {
			...save,
			pending: { caps: next.caps ?? caps, active: next.active ?? active },
		});
		await tick();
		form.requestSubmit();
	}

	function toggle(c: Capability) {
		// Store what the admin sees: the display fills in whatever is entailed, so the stored set
		// does too. Ticking Admin (or a stronger chain capability) pulls the implied ones in;
		// unticking it leaves them behind, ticked and free to edit again.
		const base = expandCapabilities(caps);
		submit({
			caps: caps.includes(c) ? base.filter((x) => x !== c) : expandCapabilities([...base, c]),
		});
	}
</script>

<!-- `--row-tint` is the one source of the row's colour (selected, else hover, else pending): the row
     paints it, and so do the sticky left cells over the opaque background they need to cover what
     scrolls under them. No transition: the sticky cells' gradient cannot animate along. -->
<Table.Row
	data-state={selected ? "selected" : undefined}
	class="bg-(--row-tint) transition-none hover:bg-(--row-tint) data-[state=selected]:bg-(--row-tint) {selected
		? '[--row-tint:var(--color-muted)]'
		: user.capabilities.length === 0
			? '[--row-tint:color-mix(in_oklab,var(--color-amber-50)_50%,transparent)] dark:[--row-tint:color-mix(in_oklab,var(--color-amber-950)_20%,transparent)] hover:[--row-tint:color-mix(in_oklab,var(--color-muted)_50%,transparent)] dark:hover:[--row-tint:color-mix(in_oklab,var(--color-muted)_50%,transparent)]'
			: '[--row-tint:transparent] hover:[--row-tint:color-mix(in_oklab,var(--color-muted)_50%,transparent)]'}"
>
	<Table.Cell class="{STICKY} left-0 w-10 max-w-10 min-w-10 py-0.5 pr-0 align-middle">
		<Checkbox
			checked={selected}
			onCheckedChange={(v) => onSelectedChange?.(v === true)}
			aria-label="Select {name}"
		/>
	</Table.Cell>

	<Table.Cell class="{STICKY} left-10 min-w-40 py-0.5 whitespace-normal align-middle shadow-[inset_-1px_0_0_var(--color-border)]">
		<form
			bind:this={form}
			id="user-form-{user.id}"
			method="POST"
			action="?/update"
			use:enhance={() => {
				// Read now: the search may have removed this row by the time the answer is here.
				const { id, username } = user;
				const map = saves;
				return async ({ result, update }) => {
					// No usable answer: the change may have been saved all the same. The row stays
					// locked until the page is reloaded, so nothing is edited on top of old values.
					if (result.type === "error") {
						toast.error(`No answer from the server. The change to ${username} may have been saved.`, {
							duration: Infinity,
							action: { label: "Reload page", onClick: () => location.reload() },
						});
						return;
					}
					// The save has its answer, so the row is free again, on the saved user or, if
					// refused, on the server state from before. Not tied to the reload below.
					const saved =
						result.type === "success"
							? (result.data?.saved as RowSave["saved"])
							: map.get(id)?.saved;
					map.set(id, { saved });
					if (result.type === "success" || result.type === "redirect") {
						await update({ reset: false });
					} else {
						toast.error(String(result.data?.error ?? "Save failed"));
					}
				};
			}}
		>
			<input type="hidden" name="user_id" value={user.id} />
			<input type="hidden" name="capabilities" value={caps.join(",")} />
			<input type="hidden" name="is_active" value={String(active)} />

			<!-- One line where it fits; wraps on narrow screens. -->
			<div class="flex flex-wrap items-center gap-x-2 gap-y-0.5">
				<a
					href="/users/{encodeURIComponent(user.username)}/profile"
					class="font-medium hover:underline"
				>
					{name}
				</a>
				<span class="text-muted-foreground font-mono text-xs">{user.username}</span>
				<Badge variant={user.is_ldap ? "secondary" : "outline"} class="text-[10px]">
					{user.is_ldap ? "LDAP" : "local"}
				</Badge>
				{#if isSelf}<Badge variant="outline" class="text-[10px]">you</Badge>{/if}
				{#if user.capabilities.length === 0}
					<span
						role="img"
						aria-label="Pending approval"
						title="Pending approval"
						class="inline-flex text-amber-700 dark:text-amber-400"
					>
						<ClockIcon class="size-4" aria-hidden="true" />
					</span>
				{/if}
			</div>
		</form>
	</Table.Cell>

	{#each ALL_CAPABILITIES as c (c)}
		{@const source = impliedBy(c)}
		<Table.Cell class="px-1 py-0.5 text-center align-middle">
			<span
				class="inline-flex size-8 items-center justify-center"
				class:opacity-50={!active}
				title={source ? `Implied by ${source}` : undefined}
			>
				<Checkbox
					checked={caps.includes(c) || source !== null}
					onCheckedChange={() => toggle(c)}
					disabled={!active || saving || source !== null}
					aria-label="{CAP_LABELS[c]} for {name}"
				/>
			</span>
		</Table.Cell>
	{/each}

	<Table.Cell class="py-0.5 text-center align-middle">
		<div class="flex items-center justify-center gap-2">
			<Switch
				checked={active}
				onCheckedChange={(v) => submit({ active: v })}
				disabled={saving}
				aria-label="Active: {name}"
			/>
			<!-- Fixed slot so the in-flight spinner never shifts the switch. -->
			<span class="text-muted-foreground inline-flex size-4 items-center" aria-live="polite">
				{#if saving}<LoaderIcon class="size-4 animate-spin" />{/if}
			</span>
		</div>
	</Table.Cell>
</Table.Row>
