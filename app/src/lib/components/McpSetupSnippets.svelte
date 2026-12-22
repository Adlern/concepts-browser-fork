<!-- The one-time box after an MCP token was created: the token itself and copy-ready setup
     for the common AI coding tools, with the token and the server URL filled in. Nothing
     here is fetchable again once dismissed. -->
<script lang="ts">
	import { toast } from "svelte-sonner";
	import * as Tabs from "$lib/components/ui/tabs";
	import { Button } from "$lib/components/ui/button";
	import CopyIcon from "@lucide/svelte/icons/copy";
	import CheckIcon from "@lucide/svelte/icons/check";
	import InfoIcon from "@lucide/svelte/icons/info";
	import {
		highlightSnippet,
		type SnippetLang,
		type SnippetToken,
	} from "$lib/snippet-highlight";
	import { mcpClientName } from "$lib/mcp-client-name";
	import type { McpTokenCreated } from "$lib/types";

	let {
		created,
		serverName,
		ondismiss,
	}: {
		created: McpTokenCreated;
		/** The MCP server's name in the client config (`McpInfo.server_name`). */
		serverName: string;
		ondismiss: () => void;
	} = $props();

	const clientName = $derived(
		mcpClientName(serverName, created.project_name ?? "", created.project_id ?? ""),
	);

	/** Single-quoted for POSIX shells: the URL is operator-set and not validated. */
	const shq = (v: string) => `'${v.replaceAll("'", `'\\''`)}'`;

	interface Snippet {
		id: string;
		label: string;
		hint: string;
		lang: SnippetLang;
		code: string;
	}

	const bearer = $derived(`Bearer ${created.token}`);
	const snippets = $derived<Snippet[]>([
		{
			id: "opencode",
			label: "OpenCode",
			hint: "Run in a terminal (OpenCode 2).",
			lang: "shell",
			code: `opencode mcp add ${clientName} --global --url ${shq(created.url)} --header "Authorization=${bearer}"`,
		},
		{
			id: "claude",
			label: "Claude Code",
			hint: "Run in a terminal.",
			lang: "shell",
			code: `claude mcp add --transport http ${clientName} ${shq(created.url)} --header "Authorization: ${bearer}"`,
		},
		{
			// `codex mcp add` only takes the name of an environment variable; its config file
			// also takes the header itself. JSON strings are valid TOML strings.
			id: "codex",
			label: "Codex",
			hint: "Add to ~/.codex/config.toml.",
			lang: "toml",
			code: [
				`[mcp_servers.${clientName}]`,
				`url = ${JSON.stringify(created.url)}`,
				`http_headers = { Authorization = ${JSON.stringify(bearer)} }`,
			].join("\n"),
		},
		{
			id: "json",
			label: "Other clients",
			hint: "The common JSON format (Cursor and many others). Some clients, such as VS Code, name the top-level key differently: check your client's MCP documentation.",
			lang: "json",
			code: JSON.stringify(
				{ mcpServers: { [clientName]: { url: created.url, headers: { Authorization: bearer } } } },
				null,
				2,
			),
		},
	]);

	const TOKEN_CLASS: Record<SnippetToken, string> = {
		command: "font-semibold text-violet-700 dark:text-violet-300",
		section: "font-semibold text-violet-700 dark:text-violet-300",
		flag: "text-sky-700 dark:text-sky-300",
		key: "text-sky-700 dark:text-sky-300",
		string: "text-emerald-700 dark:text-emerald-300",
	};

	let tab = $state("opencode");
	let copied = $state<string | null>(null);

	async function copy(id: string, text: string, what: string) {
		try {
			await navigator.clipboard.writeText(text);
			copied = id;
			toast.success(`${what} copied to clipboard`);
			setTimeout(() => {
				if (copied === id) copied = null;
			}, 1500);
		} catch {
			toast.error("Copy failed — select and copy manually");
		}
	}
</script>

<div
	class="flex flex-col gap-3 rounded-lg border border-amber-300 bg-amber-50 p-4 dark:border-amber-700 dark:bg-amber-950/30"
>
	<div class="flex items-start justify-between gap-2">
		<span class="text-sm font-medium text-amber-900 dark:text-amber-200">
			Copy your new MCP token “{created.name}” now — it won’t be shown again.
		</span>
		<button
			type="button"
			class="shrink-0 text-sm text-amber-900 underline underline-offset-2 dark:text-amber-200"
			onclick={ondismiss}
		>
			Dismiss
		</button>
	</div>

	<div class="flex items-center gap-2">
		<code
			class="min-w-0 flex-1 overflow-x-auto rounded border bg-white px-3 py-2 font-mono text-xs whitespace-nowrap dark:bg-neutral-900"
		>
			{created.token}
		</code>
		<Button
			size="sm"
			variant="outline"
			aria-label="Copy token"
			onclick={() => copy("token", created.token, "Token")}
		>
			{#if copied === "token"}<CheckIcon class="size-4" />{:else}<CopyIcon class="size-4" />{/if}
			Copy
		</Button>
	</div>

	<p class="text-muted-foreground text-xs">
		Set up as <span class="font-mono">{clientName}</span>: tokens for different projects get
		different names, so they can be set up side by side.
	</p>

	<Tabs.Root bind:value={tab}>
		<Tabs.List class="max-w-full overflow-x-auto">
			{#each snippets as s (s.id)}
				<Tabs.Trigger value={s.id}>{s.label}</Tabs.Trigger>
			{/each}
		</Tabs.List>
		{#each snippets as s (s.id)}
			<Tabs.Content value={s.id} class="pt-2">
				<div class="bg-background overflow-hidden rounded-md border">
					<div class="bg-muted/50 flex items-center justify-between gap-3 border-b py-1.5 pr-1.5 pl-3">
						<p class="text-muted-foreground text-xs">{s.hint}</p>
						<Button
							size="sm"
							variant="ghost"
							class="shrink-0"
							aria-label={`Copy ${s.label} setup`}
							onclick={() => copy(s.id, s.code, s.lang === "shell" ? "Command" : "Config")}
						>
							{#if copied === s.id}<CheckIcon class="size-4" />{:else}<CopyIcon class="size-4" />{/if}
							Copy
						</Button>
					</div>
					<!-- Breaks at spaces first, inside a long word only when it has to. -->
					<pre
						class="p-3 font-mono text-xs leading-relaxed [overflow-wrap:anywhere] whitespace-pre-wrap"><code
							>{#each highlightSnippet(s.code, s.lang) as part, i (i)}{#if part.token}<span
										class={TOKEN_CLASS[part.token]}>{part.text}</span
									>{:else}{part.text}{/if}{/each}</code
						></pre>
				</div>
			</Tabs.Content>
		{/each}
	</Tabs.Root>

	<p class="text-muted-foreground flex items-start gap-1.5 text-xs">
		<InfoIcon class="mt-px size-3.5 shrink-0" />
		Concept definitions and code you read through MCP are sent to the AI provider of the tool you
		connect.
	</p>
</div>
