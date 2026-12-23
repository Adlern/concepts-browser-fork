<script lang="ts">
	// A unified diff of prose, as GitHub serves it per file. Lines wrap — these are paragraphs,
	// not code — and the sign stays in front, so the colour is never the only signal.
	let { patch }: { patch: string } = $props();

	const lines = $derived(
		patch.split("\n").filter((l, i) => !(i === 0 && l.startsWith("@@")) && !l.startsWith("\\")),
	);
	const tint = (l: string) =>
		l.startsWith("+")
			? "bg-accent-green/20"
			: l.startsWith("-")
				? "bg-red-200/60 dark:bg-red-900/40"
				: "";
</script>

<div class="max-h-80 overflow-y-auto rounded border text-xs" role="region" aria-label="Proposed change">
	{#each lines as line, i (i)}
		{#if line.startsWith("@@")}
			<div class="text-muted-foreground px-2 text-center">⋯</div>
		{:else}
			<div class="flex gap-1.5 px-2 py-px {tint(line)}">
				<span class="w-2 shrink-0 font-mono select-none">{line.slice(0, 1)}</span>
				<span class="min-w-0 break-words whitespace-pre-wrap">{line.slice(1)}</span>
			</div>
		{/if}
	{/each}
</div>
