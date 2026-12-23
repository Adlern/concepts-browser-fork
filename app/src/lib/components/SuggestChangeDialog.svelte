<script lang="ts">
	// Suggest a change to the concept's documentation without a GitHub account: the API turns it
	// into a pull request in the docs repository, and whoever maintains that decides. Open to
	// everyone who may read — nothing is published by suggesting it.
	import { enhance } from "$app/forms";
	import { page } from "$app/state";
	import { Button } from "$lib/components/ui/button";
	import { Label } from "$lib/components/ui/label";
	import { Textarea } from "$lib/components/ui/textarea";
	import * as Dialog from "$lib/components/ui/dialog";
	import * as Alert from "$lib/components/ui/alert";
	import { toast } from "svelte-sonner";
	import PencilIcon from "@lucide/svelte/icons/pencil";
	import TriangleAlertIcon from "@lucide/svelte/icons/triangle-alert";
	import LoaderIcon from "@lucide/svelte/icons/loader-circle";
	import type { SuggestionStart } from "$lib/types";

	let { conceptId, name }: { conceptId: number; name: string } = $props();

	let open = $state(false);
	let start = $state<SuggestionStart | null>(null);
	let text = $state("");
	let message = $state("");
	let busy = $state(false);
	let errorMsg = $state<string | null>(null);

	const changed = $derived(start !== null && text.trim() !== start.text.trim());

	// What was written is kept for this tab until it is sent or discarded: closing the dialog,
	// leaving for another page or signing in again must not lose it.
	const draftKey = $derived(`suggestion:${page.data.user?.username ?? ""}:${conceptId}`);
	type Draft = { start: SuggestionStart; text: string; message: string };

	function readDraft(): Draft | null {
		try {
			return JSON.parse(sessionStorage.getItem(draftKey) ?? "null");
		} catch {
			return null;
		}
	}
	function writeDraft(draft: Draft | null) {
		try {
			if (draft) sessionStorage.setItem(draftKey, JSON.stringify(draft));
			else sessionStorage.removeItem(draftKey);
		} catch {
			// storage is full or switched off: the text lives as long as this page
		}
	}
	$effect(() => {
		if (start) writeDraft(changed ? { start, text, message } : null);
	});

	// The text is only fetched when there is no unsent change. Only the latest fetch counts: an
	// earlier one must not replace what was typed since.
	let latest = 0;
	async function load() {
		if (changed || busy) return;
		const mine = ++latest;
		start = null;
		errorMsg = null;
		const draft = readDraft();
		if (draft) {
			({ start, text, message } = draft);
			return;
		}
		let failure = "The current text could not be loaded. Please try again later.";
		try {
			const res = await fetch(`/concepts/id/${conceptId}/suggestion`);
			const answer = await res.json();
			if (mine !== latest) return;
			if (res.ok) {
				text = answer.text;
				start = answer;
				return;
			}
			failure = answer.message ?? failure;
		} catch {
			// no connection, or no JSON: the message above
		}
		if (mine === latest) errorMsg = failure;
	}

	function startOver() {
		writeDraft(null);
		start = null;
		text = "";
		message = "";
		load();
	}
</script>

<Dialog.Root bind:open onOpenChange={(o) => o && load()}>
	<Dialog.Trigger>
		{#snippet child({ props })}
			<Button
				{...props}
				variant="ghost"
				size="sm"
				class="text-foreground h-6 gap-1 px-1.5 text-xs"
				title="Suggest a change to this documentation"
			>
				<PencilIcon class="size-3.5" /> Edit
			</Button>
		{/snippet}
	</Dialog.Trigger>

	<Dialog.Content class="max-h-[calc(100dvh-2rem)] overflow-y-auto sm:max-w-3xl">
		<Dialog.Header>
			<Dialog.Title>Suggest a change to <span class="font-mono">{name}</span></Dialog.Title>
			<Dialog.Description>
				The people who maintain the documentation decide on GitHub. Until then your suggestion is
				listed on this page, with your name, for everyone who can read it.
			</Dialog.Description>
		</Dialog.Header>

		<form
			method="POST"
			action="?/suggestDocumentation"
			class="flex min-w-0 flex-col gap-4"
			use:enhance={() => {
				busy = true;
				errorMsg = null;
				return async ({ result, update }) => {
					busy = false;
					if (result.type === "success") {
						toast.success("Suggestion sent — thank you");
						open = false;
						writeDraft(null);
						start = null;
						message = "";
					} else if (result.type === "failure") {
						errorMsg = String((result.data as { error?: string })?.error ?? "Sending failed.");
						toast.error("Your suggestion was not sent");
					} else {
						// Not handed to update(): an error page or a login redirect would take the text along.
						errorMsg = "Sending failed. Your text is still here; please try again.";
						toast.error("Your suggestion was not sent");
						return;
					}
					await update({ reset: false });
				};
			}}
		>
			<input type="hidden" name="cid" value={conceptId} />
			<input type="hidden" name="base" value={start?.base ?? ""} />

			<div class="flex flex-col gap-1.5">
				<Label for="suggestion-text">
					Text <span class="text-muted-foreground font-normal">(Markdown)</span>
				</Label>
				<Textarea
					id="suggestion-text"
					name="text"
					bind:value={text}
					readonly={!start || busy}
					maxlength={200000}
					class="field-sizing-fixed h-[45dvh] font-mono text-xs"
					placeholder={start || errorMsg ? "" : "Loading…"}
				/>
			</div>

			<div class="flex flex-col gap-1.5">
				<Label for="suggestion-message">What did you change, and why?</Label>
				<Textarea
					id="suggestion-message"
					name="message"
					rows={2}
					maxlength={2000}
					bind:value={message}
					readonly={!start || busy}
					required
				/>
			</div>

			{#if errorMsg}
				<Alert.Root variant="destructive">
					<TriangleAlertIcon class="size-4" />
					<Alert.Title>{errorMsg}</Alert.Title>
				</Alert.Root>
			{/if}

			<Dialog.Footer class="items-center">
				{#if changed}
					<Button type="button" variant="ghost" disabled={busy} onclick={startOver}>
						Discard changes
					</Button>
				{/if}
				<Button type="submit" disabled={!changed || !text.trim() || !message.trim() || busy}>
					{#if busy}<LoaderIcon class="size-4 animate-spin" />{/if}
					Send suggestion
				</Button>
			</Dialog.Footer>
		</form>
	</Dialog.Content>
</Dialog.Root>
