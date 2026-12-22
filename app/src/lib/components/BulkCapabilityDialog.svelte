<script lang="ts">
	import { deserialize, enhance } from "$app/forms";
	import { goto } from "$app/navigation";
	import { untrack } from "svelte";
	import { toast } from "svelte-sonner";
	import * as AlertDialog from "$lib/components/ui/alert-dialog";
	import { Button, buttonVariants } from "$lib/components/ui/button";
	import LoaderIcon from "@lucide/svelte/icons/loader-circle";
	import MailIcon from "@lucide/svelte/icons/mail";
	import TriangleAlertIcon from "@lucide/svelte/icons/triangle-alert";
	import { CAP_LABELS, strongerChain, weakerChain } from "$lib/caps";
	import type { BulkCapabilitiesResult, BulkSkipReason, Capability } from "$lib/types";

	type Action = "assign" | "revoke";

	let {
		open = $bindable(false),
		userIds,
		capability,
		action,
		nameOf,
		loadedAt,
		mcpEnabled,
	}: {
		open?: boolean;
		/** Selected users, in table order. */
		userIds: number[];
		capability: Capability;
		action: Action;
		nameOf: (id: number) => string;
		/** Server time at which the page's current user list started reading. */
		loadedAt: number;
		/** MCP is on for this admin; without it the dialog does not mention MCP tokens. */
		mcpEnabled: boolean;
	} = $props();

	let preview = $state<BulkCapabilitiesResult | null>(null);
	let previewError = $state<string | null>(null);
	let loading = $state(false);
	// The change is sent and its outcome unknown. Stays set when no answer comes: the change may
	// have been saved all the same, so nothing may be edited on top of the old table.
	let submitting = $state(false);
	// Server time the change was saved, while the table still shows an older read. Row toggles
	// post the whole set a row shows, so a stale row could undo the change: the dialog stays in
	// front of the table until a newer read is applied.
	let savedAt = $state<number | null>(null);
	// The answer or that read did not arrive in time (or failed): a full page reload is offered.
	// A late one still counts.
	let stuck = $state(false);
	const STUCK_AFTER_MS = 15_000;
	const busy = $derived(submitting || savedAt !== null);
	// Guards against a slow preview landing after the dialog was reopened for another request.
	let requestSeq = 0;

	const label = $derived(CAP_LABELS[capability]);
	const listOf = (caps: Capability[]) => {
		const names = caps.map((c) => CAP_LABELS[c]);
		return names.length > 1 ? `${names.slice(0, -1).join(", ")} and ${names.at(-1)}` : names[0];
	};
	// What else the change touches, beyond the one capability named.
	const sideEffect = $derived.by(() => {
		if (action === "assign") {
			if (capability === "can_admin") return "Admin implies every other capability.";
			const weaker = weakerChain(capability);
			return weaker.length ? `Assigning ${label} also grants ${listOf(weaker)}.` : null;
		}
		if (capability === "can_admin")
			return "Removing Admin keeps the capabilities it implied, now stored on their own; revoke them separately if needed.";
		if (capability === "create_api_key")
			return `${mcpEnabled ? "MCP tokens stop working at once. " : ""}Existing API keys keep working until they are revoked or Read is removed.`;
		const stronger = strongerChain(capability);
		return stronger.length
			? `Revoking ${label} also removes ${listOf(stronger)}: nobody can hold those without ${label}.`
			: null;
	});

	const REASONS: Record<BulkSkipReason, string> = {
		self: "your own account (change it in its row)",
		admin: "administrators (revoke Admin first, or change them in their row)",
		inactive: "inactive accounts",
	};
	const skippedByReason = $derived(
		(["self", "admin", "inactive"] as const)
			.map((reason) => ({
				reason,
				names: (preview?.skipped ?? []).filter((s) => s.reason === reason).map((s) => nameOf(s.user_id)),
			}))
			.filter((g) => g.names.length > 0),
	);

	const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

	async function loadPreview() {
		const seq = ++requestSeq;
		loading = true;
		preview = null;
		previewError = null;
		const body = new FormData();
		body.set("user_ids", userIds.join(","));
		body.set("capability", capability);
		body.set("action", action);
		try {
			const response = await fetch("?/bulkPreview", {
				method: "POST",
				body,
				headers: { "x-sveltekit-action": "true" },
			});
			const result = deserialize(await response.text());
			if (seq !== requestSeq) return;
			if (result.type === "redirect") {
				open = false;
				await goto(result.location); // session expired: the guard sends us to login
			} else if (result.type === "success") {
				preview = (result.data?.preview as BulkCapabilitiesResult) ?? null;
			} else if (result.type === "failure") {
				previewError = String(result.data?.error ?? "Could not compute the change.");
			} else {
				previewError = "Could not compute the change.";
			}
		} catch {
			if (seq === requestSeq) previewError = "Could not reach the server.";
		} finally {
			if (seq === requestSeq) loading = false;
		}
	}

	// Fetch a fresh dry run every time the dialog opens. An effect on purpose: the parent opens
	// the dialog through `bind:open`, so no open-change callback fires, and the dry run is a
	// side effect (a request), not a value derivable from state. Untracked, or the reload after
	// the change (new `userIds` array) would run a second dry run.
	$effect(() => {
		if (open) untrack(loadPreview);
	});

	// Close once the table shows a read that started after the change was saved. Until then, each
	// of the two waits (for the answer, for that read) gets its own timeout.
	$effect(() => {
		if (savedAt !== null && loadedAt > savedAt) {
			savedAt = null;
			stuck = false;
			open = false;
			return;
		}
		if (!busy) return;
		const timer = setTimeout(() => (stuck = true), STUCK_AFTER_MS);
		return () => clearTimeout(timer);
	});
</script>

<AlertDialog.Root bind:open>
	<AlertDialog.Content
		class="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-lg"
		onEscapeKeydown={(e) => busy && e.preventDefault()}
	>
		<AlertDialog.Header>
			<AlertDialog.Title>
				{action === "assign" ? "Assign" : "Revoke"} “{label}”
				{action === "assign" ? "to" : "from"}
				{plural(userIds.length, "selected user")}?
			</AlertDialog.Title>
			<AlertDialog.Description>
				{#if sideEffect}{sideEffect}{/if}
				Applied in one step: if the change fails, nobody is changed.
			</AlertDialog.Description>
		</AlertDialog.Header>

		<div class="flex min-h-12 flex-col gap-3 text-sm" aria-live="polite">
			{#if loading}
				<div class="text-muted-foreground flex items-center gap-2">
					<LoaderIcon class="size-4 animate-spin" />
					Checking who changes…
				</div>
			{:else if previewError}
				<div
					class="border-destructive/40 bg-destructive/5 text-destructive flex items-start gap-2 rounded-md border p-3"
				>
					<TriangleAlertIcon class="mt-0.5 size-4 shrink-0" />
					<span>{previewError}</span>
				</div>
			{:else if preview}
				<dl class="grid grid-cols-[auto_1fr] gap-x-4 gap-y-1.5">
					<dt class="text-right font-semibold tabular-nums">{preview.changed.length}</dt>
					<dd>{preview.changed.length === 1 ? "user changes" : "users change"}</dd>
					{#if preview.unchanged.length}
						<dt class="text-muted-foreground text-right tabular-nums">
							{preview.unchanged.length}
						</dt>
						<dd class="text-muted-foreground">
							{action === "assign" ? "already have it" : "do not have it"}, unchanged
						</dd>
					{/if}
					{#if preview.skipped.length}
						<dt class="text-muted-foreground text-right tabular-nums">
							{preview.skipped.length}
						</dt>
						<dd class="text-muted-foreground">skipped</dd>
					{/if}
				</dl>

				{#if skippedByReason.length}
					<ul class="bg-muted/50 flex flex-col gap-1.5 rounded-md p-3 text-xs">
						{#each skippedByReason as { reason, names } (reason)}
							<li>
								<span class="font-medium">Skipped, {REASONS[reason]}:</span>
								<span class="text-muted-foreground">{names.join(", ")}</span>
							</li>
						{/each}
					</ul>
				{/if}

				{#if preview.approval_emails || preview.approval_no_address}
					<div
						class="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-xs text-amber-900 dark:border-amber-700 dark:bg-amber-950/40 dark:text-amber-200"
					>
						<MailIcon class="mt-0.5 size-4 shrink-0" />
						<span>
							{#if preview.approval_emails}
								{plural(preview.approval_emails, "pending user")}
								{preview.approval_emails === 1 ? "is" : "are"} approved and
								{preview.approval_emails === 1 ? "gets" : "get"} the approval email.
							{/if}
							{#if preview.approval_no_address}
								{plural(preview.approval_no_address, "pending user")}
								{preview.approval_no_address === 1 ? "is" : "are"} approved without an email
								address, so nobody tells them.
							{/if}
						</span>
					</div>
				{/if}
			{/if}
			{#if stuck}
				<div
					class="border-destructive/40 bg-destructive/5 text-destructive flex items-start gap-2 rounded-md border p-3"
				>
					<TriangleAlertIcon class="mt-0.5 size-4 shrink-0" />
					<span>
						{#if savedAt !== null}
							The change is saved, but the user list could not be refreshed.
						{:else}
							No answer from the server. The change may have been saved. Reload the page to see the
							current state.
						{/if}
					</span>
				</div>
			{/if}
		</div>

		<AlertDialog.Footer>
			<!-- `child`: the component's own `disabled` ignores clicks but does not show on the button. -->
			<AlertDialog.Cancel disabled={busy}>
				{#snippet child({ props })}
					<button {...props} disabled={busy}>Cancel</button>
				{/snippet}
			</AlertDialog.Cancel>
			<form
				method="POST"
				action="?/bulk"
				class="w-full sm:w-auto"
				use:enhance={({ cancel }) => {
					if (busy) return cancel();
					submitting = true;
					return async ({ result, update }) => {
						if (result.type === "error") {
							stuck = true; // no usable answer: still locked, only a reload tells
							return;
						}
						submitting = false;
						stuck = false;
						if (result.type === "success") {
							const { result: r, at } = result.data?.bulk as {
								result: BulkCapabilitiesResult;
								at: number;
							};
							const parts = [`${plural(r.changed.length, "user")} changed`];
							if (r.unchanged.length) parts.push(`${r.unchanged.length} unchanged`);
							if (r.skipped.length) parts.push(`${r.skipped.length} skipped`);
							toast.success(
								`${action === "assign" ? "Assigned" : "Revoked"} ${label}: ${parts.join(", ")}`,
							);
							savedAt = at;
							try {
								await update({ reset: false });
							} catch {
								stuck = true;
							}
						} else if (result.type === "redirect") {
							open = false;
							await goto(result.location); // session expired: back to login
						} else if (result.type === "failure") {
							toast.error(String(result.data?.error ?? "Bulk change failed"));
						}
					};
				}}
			>
				<input type="hidden" name="user_ids" value={userIds.join(",")} />
				<input type="hidden" name="capability" value={capability} />
				<input type="hidden" name="action" value={action} />
				{#if stuck}
					<Button class="w-full sm:w-auto" onclick={() => location.reload()}>Reload page</Button>
				{:else}
					<button
						type="submit"
						class="{buttonVariants({
							variant: action === 'revoke' ? 'destructive' : 'default',
						})} w-full sm:w-auto"
						disabled={loading || busy || !preview || preview.changed.length === 0}
					>
						{#if busy}<LoaderIcon class="size-4 animate-spin" />{/if}
						{action === "assign" ? "Assign" : "Revoke"}
						{#if preview}{plural(preview.changed.length, "user")}{/if}
					</button>
				{/if}
			</form>
		</AlertDialog.Footer>
	</AlertDialog.Content>
</AlertDialog.Root>
