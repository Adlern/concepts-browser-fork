<script lang="ts">
	import { SvelteMap, SvelteSet } from "svelte/reactivity";
	import { mergeProps } from "bits-ui";
	import * as Table from "$lib/components/ui/table";
	import * as Tooltip from "$lib/components/ui/tooltip";
	import * as Select from "$lib/components/ui/select";
	import * as Popover from "$lib/components/ui/popover";
	import { Input } from "$lib/components/ui/input";
	import { Button } from "$lib/components/ui/button";
	import { Checkbox } from "$lib/components/ui/checkbox";
	import UserManagementRow, { type RowSave } from "$lib/components/UserManagementRow.svelte";
	import AddUserDialog from "$lib/components/AddUserDialog.svelte";
	import BulkCapabilityDialog from "$lib/components/BulkCapabilityDialog.svelte";
	import EmailSelectedDialog from "$lib/components/EmailSelectedDialog.svelte";
	import SearchIcon from "@lucide/svelte/icons/search";
	import MailIcon from "@lucide/svelte/icons/mail";
	import XIcon from "@lucide/svelte/icons/x";
	import { CAP_DESCRIPTIONS, CAP_LABELS } from "$lib/caps";
	import { ALL_CAPABILITIES, type Capability } from "$lib/types";
	import type { PageData } from "./$types";

	let { data }: { data: PageData } = $props();

	let query = $state("");

	const filtered = $derived(
		query.trim()
			? data.users.filter((u) =>
					[u.username, u.display_name].some((field) =>
						field?.toLowerCase().includes(query.trim().toLowerCase()),
					),
				)
			: data.users,
	);

	// Selected user ids. Survives filtering: a search narrows what is shown, not what is chosen.
	const selected = new SvelteSet<number>();

	// Each row's own save (in flight, last saved), by user id. Kept here for the same reason: a
	// row hidden by the search and shown again must not forget it.
	const saves = new SvelteMap<number, RowSave>();

	// In table order (not click order), so dialogs list people predictably. Built from the
	// loaded users, so an id that vanished on reload simply stops counting.
	const selectedUsers = $derived(data.users.filter((u) => selected.has(u.id)));
	const selectedIds = $derived(selectedUsers.map((u) => u.id));
	const visibleSelected = $derived(filtered.filter((u) => selected.has(u.id)).length);
	const hiddenSelected = $derived(selectedUsers.length - visibleSelected);
	const allVisibleSelected = $derived(filtered.length > 0 && visibleSelected === filtered.length);
	const someVisibleSelected = $derived(visibleSelected > 0 && !allVisibleSelected);

	// Header box: select every user matching the search, or clear those if all already are.
	function toggleAllVisible() {
		if (allVisibleSelected) for (const u of filtered) selected.delete(u.id);
		else for (const u of filtered) selected.add(u.id);
	}

	const nameOf = (id: number) => {
		const u = data.users.find((x) => x.id === id);
		return u ? (u.display_name ?? u.username) : `#${id}`;
	};

	// Header cells stick to the top of the scroll container; opaque, with the bottom border drawn
	// as a shadow because a sticky cell's own border scrolls away with border-collapse off.
	const HEAD = "bg-background sticky top-0 shadow-[inset_0_-1px_0_var(--color-border)]";

	// Whose header description is open: one at a time, and closed when focus moves on.
	let described = $state<Capability | null>(null);
	const describe = (c: Capability, open: boolean) => {
		if (open) described = c;
		else if (described === c) described = null;
	};

	let bulkCapability = $state<Capability | "">("");
	let bulkAction = $state<"assign" | "revoke">("assign");
	let bulkOpen = $state(false);
	let emailOpen = $state(false);

	function openBulk(action: "assign" | "revoke") {
		bulkAction = action;
		bulkOpen = true;
	}
</script>

<svelte:head><title>User management</title></svelte:head>

<div class="mx-auto flex max-w-6xl flex-col gap-6 px-4 py-6" class:pb-36={selectedUsers.length > 0}>
	<div class="flex items-start justify-between gap-4">
		<h1 class="text-2xl font-semibold tracking-tight">User management</h1>
		<AddUserDialog />
	</div>

	<div class="relative w-full max-w-xs">
		<SearchIcon
			class="text-muted-foreground pointer-events-none absolute top-1/2 left-3 size-4 -translate-y-1/2"
		/>
		<Input
			type="search"
			placeholder="Search by username…"
			bind:value={query}
			aria-label="Search users by username"
			class="pl-9"
		/>
	</div>

	<!-- Own scroll container (not Table.Root, whose inner overflow-x wrapper would break the
	     sticky header): the header row sticks to the top, select + user cells to the left. -->
	<div class="max-h-[calc(100dvh-14rem)] min-h-64 overflow-auto rounded-lg border">
		<table
			class="w-full caption-bottom border-separate border-spacing-0 text-sm [&_tbody_td]:border-b [&_tbody_tr:last-child_td]:border-b-0"
		>
			<Table.Header>
				<Table.Row class="hover:bg-transparent">
					<Table.Head class="{HEAD} left-0 z-30 w-10 max-w-10 min-w-10 pr-0">
						<Checkbox
							checked={allVisibleSelected}
							indeterminate={someVisibleSelected}
							onCheckedChange={toggleAllVisible}
							disabled={filtered.length === 0}
							aria-label={query.trim() ? "Select all users matching the search" : "Select all users"}
						/>
					</Table.Head>
					<Table.Head
						class="{HEAD} left-10 z-30 shadow-[inset_-1px_-1px_0_var(--color-border)]"
					>
						User
					</Table.Head>
					{#each ALL_CAPABILITIES as c (c)}
						<Table.Head class="{HEAD} z-20 px-1 text-center text-xs">
							<!-- Hover shows the tooltip; click, tap or Enter opens the same text as a
							     popover (touch devices never hover). -->
							<Popover.Root bind:open={() => described === c, (open) => describe(c, open)}>
								<Tooltip.Root>
									<Tooltip.Trigger>
										{#snippet child({ props })}
											<Popover.Trigger
												{...mergeProps(props, { onblur: () => describe(c, false) })}
												class="decoration-muted-foreground/50 hover:decoration-foreground focus-visible:ring-ring/50 cursor-help rounded-sm underline decoration-dotted underline-offset-4 outline-none focus-visible:ring-3"
												aria-label="{CAP_LABELS[c]}: what it grants"
											>
												{CAP_LABELS[c]}
											</Popover.Trigger>
										{/snippet}
									</Tooltip.Trigger>
									<Tooltip.Content class="max-w-64 text-center">
										{CAP_DESCRIPTIONS[c]}
									</Tooltip.Content>
								</Tooltip.Root>
								<!-- Nothing in it to focus: focus stays on the header label, and closing must
								     not pull it back there once Tab has moved it on. -->
								<Popover.Content
									class="w-64 gap-1 p-3 text-xs"
									trapFocus={false}
									onOpenAutoFocus={(e) => e.preventDefault()}
									onCloseAutoFocus={(e) => e.preventDefault()}
								>
									<p class="font-medium">{CAP_LABELS[c]}</p>
									<p class="text-muted-foreground">{CAP_DESCRIPTIONS[c]}</p>
								</Popover.Content>
							</Popover.Root>
						</Table.Head>
					{/each}
					<Table.Head class="{HEAD} z-20 w-24 text-center text-xs">Active</Table.Head>
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each filtered as user (user.id)}
					<UserManagementRow
						{user}
						loadedAt={data.loadedAt}
						{saves}
						isSelf={user.id === data.user?.id}
						selected={selected.has(user.id)}
						onSelectedChange={(v) => (v ? selected.add(user.id) : selected.delete(user.id))}
					/>
				{:else}
					<Table.Row>
						<Table.Cell
							colspan={ALL_CAPABILITIES.length + 3}
							class="text-muted-foreground py-8 text-center text-sm"
						>
							No users match “{query}”.
						</Table.Cell>
					</Table.Row>
				{/each}
			</Table.Body>
		</table>
	</div>
</div>

{#if selectedUsers.length > 0}
	<!-- Floating action bar: stays in reach while scrolling a long list, and on a phone. -->
	<div
		class="bg-background/95 supports-[backdrop-filter]:bg-background/80 fixed inset-x-0 bottom-4 z-40 mx-auto flex w-fit max-w-[calc(100%-2rem)] flex-wrap items-center gap-x-3 gap-y-2 rounded-xl border px-3 py-2 shadow-lg backdrop-blur"
		role="region"
		aria-label="Bulk actions for selected users"
	>
		<div class="flex items-center gap-1 text-sm">
			<span class="font-medium tabular-nums">{selectedUsers.length} selected</span>
			{#if hiddenSelected > 0}
				<span class="text-muted-foreground">({hiddenSelected} hidden by search)</span>
			{/if}
			<Button
				variant="ghost"
				size="icon-sm"
				onclick={() => selected.clear()}
				aria-label="Clear selection"
				title="Clear selection"
			>
				<XIcon />
			</Button>
		</div>

		<div class="bg-border hidden h-6 w-px sm:block"></div>

		<div class="flex items-center gap-2">
			<Select.Root type="single" bind:value={bulkCapability}>
				<Select.Trigger class="w-36" size="sm" aria-label="Capability to assign or revoke">
					{bulkCapability ? CAP_LABELS[bulkCapability] : "Capability…"}
				</Select.Trigger>
				<Select.Content>
					{#each ALL_CAPABILITIES as c (c)}
						<Select.Item value={c}>{CAP_LABELS[c]}</Select.Item>
					{/each}
				</Select.Content>
			</Select.Root>
			<Button size="sm" disabled={!bulkCapability} onclick={() => openBulk("assign")}>Assign</Button>
			<Button
				size="sm"
				variant="outline"
				class="text-destructive hover:text-destructive"
				disabled={!bulkCapability}
				onclick={() => openBulk("revoke")}
			>
				Revoke
			</Button>
		</div>

		<div class="bg-border hidden h-6 w-px sm:block"></div>

		<Button size="sm" variant="outline" onclick={() => (emailOpen = true)}>
			<MailIcon class="size-4" />
			Email selected
		</Button>
	</div>
{/if}

{#if bulkCapability}
	<BulkCapabilityDialog
		bind:open={bulkOpen}
		userIds={selectedIds}
		capability={bulkCapability}
		action={bulkAction}
		{nameOf}
		loadedAt={data.loadedAt}
		mcpEnabled={data.user?.mcp_enabled ?? false}
	/>
{/if}

<EmailSelectedDialog
	bind:open={emailOpen}
	recipients={selectedUsers.map((u) => ({
		id: u.id,
		name: u.display_name ?? u.username,
		email: u.email,
		active: u.is_active,
	}))}
/>
