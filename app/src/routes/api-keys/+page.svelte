<script lang="ts">
	import { enhance } from "$app/forms";
	import { toast } from "svelte-sonner";
	import { SvelteSet } from "svelte/reactivity";
	import * as Table from "$lib/components/ui/table";
	import * as Dialog from "$lib/components/ui/dialog";
	import { Button } from "$lib/components/ui/button";
	import { Input } from "$lib/components/ui/input";
	import { Label } from "$lib/components/ui/label";
	import { Badge } from "$lib/components/ui/badge";
	import { Checkbox } from "$lib/components/ui/checkbox";
	import KeyRoundIcon from "@lucide/svelte/icons/key-round";
	import CopyIcon from "@lucide/svelte/icons/copy";
	import LoaderIcon from "@lucide/svelte/icons/loader-circle";
	import { formatTimestamp } from "$lib/format";
	import PlugIcon from "@lucide/svelte/icons/plug";
	import TriangleAlertIcon from "@lucide/svelte/icons/triangle-alert";
	import McpSetupSnippets from "$lib/components/McpSetupSnippets.svelte";
	import {
		MCP_TOKEN_DEFAULT_EXPIRY_DAYS,
		MCP_TOKEN_EXPIRY_OPTIONS_DAYS,
		type ApiKeyCreated,
		type Capability,
		type McpTokenCreated,
	} from "$lib/types";
	import type { PageData } from "./$types";

	let { data }: { data: PageData } = $props();

	const CAP_LABELS: Record<Capability, string> = {
		can_read: "Read",
		can_read_detail: "Read code",
		can_edit: "Edit",
		can_publish: "Publish",
		create_api_key: "API keys",
		add_project: "Add projects",
		can_admin: "Admin",
	};

	const EXPIRY_OPTIONS = [
		{ label: "30 days", value: "30" },
		{ label: "90 days", value: "90" },
		{ label: "1 year", value: "365" },
		{ label: "Never", value: "" },
	];

	let dialogOpen = $state(false);
	let name = $state("");
	let expiry = $state("365");
	const scopes = new SvelteSet<Capability>();
	let creating = $state(false);
	// The one-time plaintext of the just-created key, surfaced until dismissed.
	let newKey = $state<ApiKeyCreated | null>(null);

	// What a fresh key is for, almost always: corr-vars needs the snippets, so "Read code"
	// when grantable, plain "Read" otherwise. Mirrors what non-admins get server-side.
	function seedDefaultScope() {
		scopes.clear();
		if (data.grantableScopes.includes("can_read_detail")) scopes.add("can_read_detail");
		else if (data.grantableScopes.includes("can_read")) scopes.add("can_read");
	}
	seedDefaultScope();

	function resetForm() {
		name = "";
		expiry = "365";
		seedDefaultScope();
	}

	function toggle(c: Capability) {
		if (scopes.has(c)) scopes.delete(c);
		else scopes.add(c);
	}

	async function copyKey() {
		if (!newKey) return;
		try {
			await navigator.clipboard.writeText(newKey.key);
			toast.success("Key copied to clipboard");
		} catch {
			toast.error("Copy failed — select and copy manually");
		}
	}

	// --- MCP tokens (section shown only when the loader returned `mcp`) ---
	const MCP_EXPIRY_LABELS: Record<number, string> = { 30: "30 days", 90: "90 days", 365: "1 year" };
	const mcpFirstUsable = () => data.mcp?.projects.find((p) => p.usable)?.id ?? "";

	let mcpDialogOpen = $state(false);
	let mcpName = $state("");
	let mcpProject = $state(mcpFirstUsable());
	let mcpExpiry = $state(String(MCP_TOKEN_DEFAULT_EXPIRY_DAYS));
	let mcpCreating = $state(false);
	let newMcp = $state<McpTokenCreated | null>(null);
	const mcpHasUsable = $derived(!!data.mcp?.projects.some((p) => p.usable));

	function resetMcpForm() {
		mcpName = "";
		mcpProject = mcpFirstUsable();
		mcpExpiry = String(MCP_TOKEN_DEFAULT_EXPIRY_DAYS);
	}

	function keyStatus(k: { revoked: boolean; expires_at: string | null }): {
		label: string;
		variant: "secondary" | "outline" | "destructive";
	} {
		if (k.revoked) return { label: "Revoked", variant: "destructive" };
		if (k.expires_at && new Date(`${k.expires_at}Z`) < new Date())
			return { label: "Expired", variant: "destructive" };
		return { label: "Active", variant: "secondary" };
	}
</script>

<svelte:head><title>API keys</title></svelte:head>

<div class="mx-auto flex max-w-4xl flex-col gap-6 px-4 py-6">
	<div class="flex items-start justify-between gap-4">
		<h1 class="text-2xl font-semibold tracking-tight">API keys</h1>

		<Dialog.Root
			bind:open={dialogOpen}
			onOpenChange={(v) => {
				if (!v) resetForm();
			}}
		>
			<Dialog.Trigger>
				{#snippet child({ props })}
					<Button {...props} size="sm">
						<KeyRoundIcon class="size-4" />
						New key
					</Button>
				{/snippet}
			</Dialog.Trigger>
			<Dialog.Content class="sm:max-w-lg">
				<Dialog.Header>
					<Dialog.Title>Create an API key</Dialog.Title>
					<Dialog.Description>
						The full key is shown only once, right after creation. Store it somewhere safe.
					</Dialog.Description>
				</Dialog.Header>

				<form
					method="POST"
					action="?/create"
					class="flex flex-col gap-4"
					use:enhance={() => {
						creating = true;
						return async ({ result, update }) => {
							creating = false;
							if (result.type === "success" && result.data?.created) {
								newKey = result.data.created as ApiKeyCreated;
								dialogOpen = false;
								resetForm();
								await update(); // refresh the list
							} else if (result.type === "failure") {
								toast.error(String(result.data?.error ?? "Could not create key"));
							}
						};
					}}
				>
					<div class="flex flex-col gap-1.5">
						<Label for="key-name">Name</Label>
						<Input
							id="key-name"
							name="name"
							bind:value={name}
							placeholder="e.g. CI pipeline"
							required
						/>
					</div>

					<div class="flex flex-col gap-2">
						<Label>Scopes</Label>
						{#if data.isAdmin}
							<div class="flex flex-wrap gap-x-4 gap-y-2">
								{#each data.grantableScopes as c (c)}
									<Label class="flex cursor-pointer items-center gap-1.5 text-sm font-normal">
										<Checkbox checked={scopes.has(c)} onCheckedChange={() => toggle(c)} />
										{CAP_LABELS[c]}
									</Label>
								{/each}
							</div>
							<p class="text-muted-foreground text-xs">
								Leave all unchecked for a key that authenticates but can do nothing on its own.
							</p>
						{:else}
							<p class="text-muted-foreground text-sm">
								Your keys are <span class="font-medium">read-only</span> — they can query concepts
								(including code, as far as you may read it) and nothing else.
							</p>
						{/if}
					</div>

					<div class="flex flex-col gap-1.5">
						<Label for="key-expiry">Expires</Label>
						<select
							id="key-expiry"
							name="expires_in_days"
							bind:value={expiry}
							class="border-input bg-background ring-offset-background focus-visible:ring-ring h-9 rounded-md border px-3 py-1 text-sm focus-visible:ring-2 focus-visible:outline-none"
						>
							{#each EXPIRY_OPTIONS as opt (opt.value)}
								<option value={opt.value}>{opt.label}</option>
							{/each}
						</select>
					</div>

					<input type="hidden" name="scopes" value={[...scopes].join(",")} />

					<Dialog.Footer>
						<Button type="submit" disabled={creating || !name.trim()}>
							{#if creating}<LoaderIcon class="size-4 animate-spin" />{/if}
							Create key
						</Button>
					</Dialog.Footer>
				</form>
			</Dialog.Content>
		</Dialog.Root>
	</div>

	<!-- One-time plaintext of a freshly created key. -->
	{#if newKey}
		<div class="rounded-lg border border-amber-300 bg-amber-50 p-4 dark:border-amber-700 dark:bg-amber-950/30">
			<div class="flex items-center justify-between gap-2">
				<span class="text-sm font-medium text-amber-900 dark:text-amber-200">
					Copy your new key “{newKey.name}” now — it won’t be shown again.
				</span>
				<button
					type="button"
					class="text-amber-900 underline underline-offset-2 dark:text-amber-200"
					onclick={() => (newKey = null)}
				>
					Dismiss
				</button>
			</div>
			<div class="mt-2 flex items-center gap-2">
				<code
					class="flex-1 overflow-x-auto rounded border bg-white px-3 py-2 font-mono text-xs whitespace-nowrap dark:bg-neutral-900"
				>
					{newKey.key}
				</code>
				<Button size="sm" variant="outline" onclick={copyKey}>
					<CopyIcon class="size-4" />
					Copy
				</Button>
			</div>
		</div>
	{/if}

	<div class="rounded-lg border">
		<Table.Root>
			<Table.Header>
				<Table.Row>
					<Table.Head>Name</Table.Head>
					<Table.Head>Scopes</Table.Head>
					<Table.Head>Expires</Table.Head>
					<Table.Head>Last used</Table.Head>
					<Table.Head class="w-24 text-center">Status</Table.Head>
					<Table.Head class="w-24"></Table.Head>
				</Table.Row>
			</Table.Header>
			<Table.Body>
				{#each data.keys as key (key.id)}
					{@const status = keyStatus(key)}
					<Table.Row>
						<Table.Cell>
							<div class="flex flex-col gap-0.5">
								<span class="font-medium">{key.name}</span>
								<span class="text-muted-foreground font-mono text-xs">{key.key_prefix}…</span>
							</div>
						</Table.Cell>
						<Table.Cell>
							<div class="flex flex-wrap gap-1">
								{#each key.scopes as s (s)}
									<Badge variant="outline" class="text-[10px]">{CAP_LABELS[s] ?? s}</Badge>
								{:else}
									<span class="text-muted-foreground text-xs">none</span>
								{/each}
							</div>
						</Table.Cell>
						<Table.Cell class="text-sm">
							{key.expires_at ? formatTimestamp(key.expires_at) : "Never"}
						</Table.Cell>
						<Table.Cell class="text-muted-foreground text-sm">
							{key.last_used_at ? formatTimestamp(key.last_used_at) : "Never"}
						</Table.Cell>
						<Table.Cell class="text-center">
							<Badge variant={status.variant} class="text-[10px]">{status.label}</Badge>
						</Table.Cell>
						<Table.Cell>
							{#if !key.revoked}
								<form
									method="POST"
									action="?/revoke"
									use:enhance={() => {
										return async ({ result, update }) => {
											await update();
											if (result.type === "success") toast.success(`Revoked ${key.name}`);
											else if (result.type === "failure")
												toast.error(String(result.data?.error ?? "Revoke failed"));
										};
									}}
								>
									<input type="hidden" name="key_id" value={key.id} />
									<Button
										type="submit"
										size="sm"
										variant="outline"
										class="text-destructive hover:text-destructive"
									>
										Revoke
									</Button>
								</form>
							{/if}
						</Table.Cell>
					</Table.Row>
				{:else}
					<Table.Row>
						<Table.Cell colspan={6} class="text-muted-foreground py-8 text-center text-sm">
							No API keys yet. Create one to authenticate scripts and CI.
						</Table.Cell>
					</Table.Row>
				{/each}
			</Table.Body>
		</Table.Root>
	</div>

	<!-- MCP: only when this deployment has it on and the reader may use it (no nav, no banner). -->
	{#if data.mcp}
		{@const mcp = data.mcp}
		<section id="mcp" class="flex scroll-mt-20 flex-col gap-4 pt-4">
			<div class="flex items-start justify-between gap-4">
				<div class="flex flex-col gap-1">
					<h2 class="text-lg font-semibold tracking-tight">MCP</h2>
					<p class="text-muted-foreground max-w-prose text-sm">
						Tokens for AI coding tools such as OpenCode, Claude Code or Codex. A token reads concepts
						for one project, read-only and as far as you may read, and works only on the MCP
						server, not on the REST API.
					</p>
				</div>

				<Dialog.Root
					bind:open={mcpDialogOpen}
					onOpenChange={(v) => {
						// On open, too: the project list may have changed since the page loaded.
						if (!v || !mcp.projects.some((p) => p.usable && p.id === mcpProject))
							resetMcpForm();
					}}
				>
					<Dialog.Trigger>
						{#snippet child({ props })}
							<Button {...props} size="sm" variant="outline" class="shrink-0">
								<PlugIcon class="size-4" />
								New MCP token
							</Button>
						{/snippet}
					</Dialog.Trigger>
					<Dialog.Content class="sm:max-w-lg">
						<Dialog.Header>
							<Dialog.Title>Create an MCP token</Dialog.Title>
							<Dialog.Description>
								The token is shown once, right after creation, together with the setup
								for your tool.
							</Dialog.Description>
						</Dialog.Header>

						<form
							method="POST"
							action="?/createMcp"
							class="flex flex-col gap-4"
							use:enhance={() => {
								mcpCreating = true;
								return async ({ result, update }) => {
									mcpCreating = false;
									if (result.type === "success" && result.data?.mcpCreated) {
										newMcp = result.data.mcpCreated as McpTokenCreated;
										mcpDialogOpen = false;
										resetMcpForm();
										await update();
									} else if (result.type === "failure") {
										toast.error(String(result.data?.error ?? "Could not create token"));
									}
								};
							}}
						>
							<div class="flex flex-col gap-1.5">
								<Label for="mcp-name">Name</Label>
								<Input
									id="mcp-name"
									name="name"
									bind:value={mcpName}
									maxlength={128}
									placeholder="e.g. Claude Code on my laptop"
									required
								/>
							</div>

							<div class="flex flex-col gap-1.5">
								<Label for="mcp-project">Project</Label>
								<select
									id="mcp-project"
									name="project_id"
									bind:value={mcpProject}
									required
									class="border-input bg-background ring-offset-background focus-visible:ring-ring h-9 rounded-md border px-3 py-1 text-sm focus-visible:ring-2 focus-visible:outline-none"
								>
									{#if !mcpHasUsable}
										<option value="" disabled>No usable project</option>
									{/if}
									{#each mcp.projects as p (p.id)}
										<option value={p.id} disabled={!p.usable}>
											{p.name}{p.usable ? "" : " — licence not accepted"}
										</option>
									{/each}
								</select>
								{#if mcpHasUsable}
									<p class="text-muted-foreground text-xs">
										Every read through this token is logged against this project.
									</p>
								{:else}
									<p class="text-muted-foreground text-xs">
										No project can be used yet. Register one under <a
											href="/projects"
											class="underline underline-offset-2">Projects</a
										>, or ask its lead to accept the current licence.
									</p>
								{/if}
							</div>

							<div class="flex flex-col gap-1.5">
								<Label for="mcp-expiry">Expires</Label>
								<select
									id="mcp-expiry"
									name="expires_in_days"
									bind:value={mcpExpiry}
									class="border-input bg-background ring-offset-background focus-visible:ring-ring h-9 rounded-md border px-3 py-1 text-sm focus-visible:ring-2 focus-visible:outline-none"
								>
									{#each MCP_TOKEN_EXPIRY_OPTIONS_DAYS as d (d)}
										<option value={String(d)}>{MCP_EXPIRY_LABELS[d] ?? `${d} days`}</option>
									{/each}
								</select>
							</div>

							<div
								role="note"
								class="flex items-start gap-2 rounded-md border border-amber-300 bg-amber-50 p-3 text-sm text-amber-900 dark:border-amber-700 dark:bg-amber-950/40 dark:text-amber-200"
							>
								<TriangleAlertIcon class="mt-0.5 size-4 shrink-0" aria-hidden="true" />
								<p>
									Concept definitions and documentation will be sent to the AI provider you
									configure this MCP server with. Ensure that all applicable data protection
									regulations are followed.
								</p>
							</div>

							<Dialog.Footer>
								<Button
									type="submit"
									disabled={mcpCreating || !mcpName.trim() || !mcpProject || !mcpHasUsable}
								>
									{#if mcpCreating}<LoaderIcon class="size-4 animate-spin" />{/if}
									Create token
								</Button>
							</Dialog.Footer>
						</form>
					</Dialog.Content>
				</Dialog.Root>
			</div>

			{#if newMcp}
				<McpSetupSnippets
					created={newMcp}
					serverName={mcp.info.server_name}
					ondismiss={() => (newMcp = null)}
				/>
			{/if}

			<div class="overflow-x-auto rounded-lg border">
				<Table.Root>
					<Table.Header>
						<Table.Row>
							<Table.Head>Name</Table.Head>
							<Table.Head>Project</Table.Head>
							<Table.Head>Expires</Table.Head>
							<Table.Head>Last used</Table.Head>
							<Table.Head class="w-24 text-center">Status</Table.Head>
							<Table.Head class="w-24"></Table.Head>
						</Table.Row>
					</Table.Header>
					<Table.Body>
						{#each mcp.info.tokens as token (token.id)}
							{@const status = keyStatus(token)}
							<Table.Row>
								<Table.Cell>
									<div class="flex flex-col gap-0.5">
										<span class="font-medium">{token.name}</span>
										<span class="text-muted-foreground font-mono text-xs">{token.key_prefix}…</span>
									</div>
								</Table.Cell>
								<Table.Cell class="text-sm">
									{#if token.project_name}
										<span class="font-mono text-xs">{token.project_name}</span>
									{:else}
										<span class="text-muted-foreground text-xs">—</span>
									{/if}
								</Table.Cell>
								<Table.Cell class="text-sm">
									{token.expires_at ? formatTimestamp(token.expires_at) : "Never"}
								</Table.Cell>
								<Table.Cell class="text-muted-foreground text-sm">
									{token.last_used_at ? formatTimestamp(token.last_used_at) : "Never"}
								</Table.Cell>
								<Table.Cell class="text-center">
									<Badge variant={status.variant} class="text-[10px]">{status.label}</Badge>
								</Table.Cell>
								<Table.Cell>
									{#if !token.revoked}
										<form
											method="POST"
											action="?/revoke"
											use:enhance={() => {
												return async ({ result, update }) => {
													await update();
													if (result.type === "success") toast.success(`Revoked ${token.name}`);
													else if (result.type === "failure")
														toast.error(String(result.data?.error ?? "Revoke failed"));
												};
											}}
										>
											<input type="hidden" name="key_id" value={token.id} />
											<Button
												type="submit"
												size="sm"
												variant="outline"
												class="text-destructive hover:text-destructive"
											>
												Revoke
											</Button>
										</form>
									{/if}
								</Table.Cell>
							</Table.Row>
						{:else}
							<Table.Row>
								<Table.Cell colspan={6} class="text-muted-foreground py-8 text-center text-sm">
									No MCP tokens yet.
								</Table.Cell>
							</Table.Row>
						{/each}
					</Table.Body>
				</Table.Root>
			</div>
		</section>
	{/if}
</div>
