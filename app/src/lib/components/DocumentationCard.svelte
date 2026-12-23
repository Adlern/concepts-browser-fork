<script lang="ts">
	import { enhance } from "$app/forms";
	import * as Card from "$lib/components/ui/card";
	import { Badge } from "$lib/components/ui/badge";
	import { Button } from "$lib/components/ui/button";
	import { Input } from "$lib/components/ui/input";
	import { Label } from "$lib/components/ui/label";
	import { Textarea } from "$lib/components/ui/textarea";
	import { cn } from "$lib/utils";
	import { conceptContext } from "$lib/concept-context";
	import FileTextIcon from "@lucide/svelte/icons/file-text";
	import ExternalLinkIcon from "@lucide/svelte/icons/external-link";
	import TriangleAlertIcon from "@lucide/svelte/icons/triangle-alert";
	import LoaderCircleIcon from "@lucide/svelte/icons/loader-circle";
	import PencilIcon from "@lucide/svelte/icons/pencil";
	import GitPullRequestIcon from "@lucide/svelte/icons/git-pull-request";
	import GitPullRequestDraftIcon from "@lucide/svelte/icons/git-pull-request-draft";
	import ChevronRightIcon from "@lucide/svelte/icons/chevron-right";
	import SuggestChangeDialog from "$lib/components/SuggestChangeDialog.svelte";
	import PatchView from "$lib/components/PatchView.svelte";
	import Markdown from "$lib/components/docs/Markdown.svelte";
	import type { DocNode } from "$lib/docs/types";
	import type { ConceptDetail, DocSource } from "$lib/types";

	let {
		concept,
		docSource,
		docNodes = null,
		canEdit,
		canPublish,
	}: {
		concept: ConceptDetail;
		/** Where the documentation is maintained; undefined when that could not be found out. */
		docSource: Promise<DocSource | undefined>;
		/** `concept.doc_body`, parsed on the server. */
		docNodes?: DocNode[] | null;
		canEdit: boolean;
		canPublish: boolean;
	} = $props();

	// With a documentation repository the file there is the source: edits go
	// through pull requests, and an in-app edit would be overwritten on the next pull.
	// Until the source is known (`undefined`), neither way of editing is offered.
	let source = $state<DocSource | undefined>();
	let sourceOf: number | undefined;
	$effect(() => {
		let current = true;
		// A refresh of the same concept keeps the old answer until the new one is there:
		// clearing it would take an open suggestion dialog, and its text, away.
		if (sourceOf !== concept.id) {
			source = undefined;
			sourceOf = concept.id;
		}
		docSource.then((s) => {
			if (current && s) source = s;
		});
		return () => {
			current = false;
		};
	});
	const inApp = $derived(source?.external === false);

	const pinnedConcept = conceptContext();

	let editing = $state(false);
	let saving = $state(false);
	let errorMsg = $state<string | null>(null);

	// Common workflow labels → badge tint; anything unrecognized renders neutral. The status
	// is a free-form string in the DB, so this is presentation-only.
	const STATUS_CLASS: Record<string, string> = {
		"in production": "bg-accent-green/25 text-accent-green-fg dark:bg-accent-green/25 dark:text-accent-green-fg-dark",
		done: "bg-accent-green/25 text-accent-green-fg dark:bg-accent-green/25 dark:text-accent-green-fg-dark",
		"in progress": "bg-accent-mango/25 text-accent-mango-fg dark:bg-accent-mango/25 dark:text-accent-mango-fg-dark",
		draft: "bg-accent-mango/25 text-accent-mango-fg dark:bg-accent-mango/25 dark:text-accent-mango-fg-dark",
		review: "bg-blue-200 text-blue-900 dark:bg-blue-900/40 dark:text-blue-200",
		deprecated: "bg-red-200 text-red-900 dark:bg-red-900/40 dark:text-red-200",
	};
	const statusClass = (s: string) =>
		STATUS_CLASS[s.toLowerCase()] ?? "bg-muted text-muted-foreground";

	const hasContent = $derived(
		Boolean(docNodes?.length || concept.doc_clinical || concept.doc_implementation || concept.doc_caveats),
	);
</script>

<!-- Clinical documentation, stored on the concept itself. Editable in-app; deployments that
     sync from Notion get in-app edits overwritten on the next reimport. Deployments with a
     documentation repository (DOCS_REPO) change it through pull requests there, which can be
     suggested here (DOCS_REPO_SUGGEST_TOKEN). The repository may be private, so nothing here
     links to it: the open pull requests are shown with their diffs instead. -->
<Card.Root class="bg-muted/40">
	<Card.Header>
		<Card.Title class="text-muted-foreground flex items-center gap-2 text-sm font-medium">
			<FileTextIcon class="size-4" /> Documentation
			<span class="ml-auto flex items-center gap-1.5">
				{#if concept.doc_status && !editing}
					<Badge class={cn(statusClass(concept.doc_status))}>{concept.doc_status}</Badge>
				{/if}
				{#if source?.suggest && source.name}
					{#key concept.id}
						<SuggestChangeDialog conceptId={concept.id} name={source.name} />
					{/key}
				{:else if inApp && (canEdit || canPublish) && !editing}
					<Button
						variant="ghost"
						size="sm"
						class="text-foreground h-6 gap-1 px-1.5 text-xs"
						title="Edit documentation"
						onclick={() => {
							errorMsg = null;
							editing = true;
						}}
					>
						<PencilIcon class="size-3.5" /> Edit
					</Button>
				{/if}
			</span>
		</Card.Title>
	</Card.Header>
	<Card.Content class="text-sm">
		{#if editing}
			<form
				method="POST"
				action="?/saveDocumentation"
				class="flex flex-col gap-3"
				use:enhance={() => {
					saving = true;
					errorMsg = null;
					return async ({ result, update }) => {
						saving = false;
						if (result.type === "failure") {
							errorMsg = (result.data as { error?: string })?.error ?? "Saving failed.";
						} else {
							editing = false;
						}
						await update({ reset: false });
					};
				}}
			>
				<input type="hidden" name="cid" value={pinnedConcept.id} />
				{#if canPublish}
					<div class="flex flex-col gap-1.5">
						<Label for="doc-status">Status</Label>
						<Input
							id="doc-status"
							name="status"
							value={concept.doc_status ?? ""}
							placeholder="e.g. In Production"
						/>
					</div>
				{/if}
				{#if canEdit && concept.doc_body != null}
					<!-- Left over from a documentation repository the deployment no longer uses. -->
					<div class="flex flex-col gap-1.5">
						<Label for="doc-body">Documentation (Markdown)</Label>
						<Textarea id="doc-body" name="body" rows={12} value={concept.doc_body} />
					</div>
				{:else if canEdit}
					<div class="flex flex-col gap-1.5">
						<Label for="doc-clinical">Clinical description</Label>
						<Textarea id="doc-clinical" name="clinical" rows={4} value={concept.doc_clinical ?? ""} />
					</div>
					<div class="flex flex-col gap-1.5">
						<Label for="doc-implementation">Implementation description</Label>
						<Textarea
							id="doc-implementation"
							name="implementation"
							rows={4}
							value={concept.doc_implementation ?? ""}
						/>
					</div>
					<div class="flex flex-col gap-1.5">
						<Label for="doc-caveats">Known caveats</Label>
						<Textarea id="doc-caveats" name="caveats" rows={3} value={concept.doc_caveats ?? ""} />
					</div>
				{/if}
				{#if errorMsg}
					<p class="text-destructive text-xs">{errorMsg}</p>
				{/if}
				<div class="flex items-center gap-2">
					<Button type="submit" size="sm" disabled={saving}>
						{#if saving}<LoaderCircleIcon class="size-3.5 animate-spin" />{/if}
						Save
					</Button>
					<Button
						type="button"
						variant="ghost"
						size="sm"
						disabled={saving}
						onclick={() => (editing = false)}
					>
						Cancel
					</Button>
				</div>
			</form>
		{:else}
			<div class="flex flex-col gap-3">
				{#if docNodes?.length}
					<!-- Single line breaks are kept: much of the text was written as plain text. -->
					<div class="flex flex-col gap-2 break-words [&_li]:whitespace-pre-line [&_p]:whitespace-pre-line">
						<Markdown nodes={docNodes} />
					</div>
				{/if}

				{#if concept.doc_caveats}
					<div
						class="flex gap-1.5 rounded-md border border-accent-mango/40 bg-accent-mango/10 px-2.5 py-2 text-xs text-accent-mango-fg dark:border-accent-mango/50 dark:bg-accent-mango/15 dark:text-accent-mango-fg-dark"
					>
						<TriangleAlertIcon class="mt-0.5 size-3.5 shrink-0" />
						<div><span class="font-medium">Caveats.</span> {concept.doc_caveats}</div>
					</div>
				{/if}

				{#if concept.doc_clinical}
					<div class="flex flex-col gap-0.5">
						<span class="text-muted-foreground text-xs font-medium">Clinical</span>
						<p class="whitespace-pre-line">{concept.doc_clinical}</p>
					</div>
				{/if}

				{#if concept.doc_implementation}
					<div class="flex flex-col gap-0.5">
						<span class="text-muted-foreground text-xs font-medium">Implementation</span>
						<p class="whitespace-pre-line">{concept.doc_implementation}</p>
					</div>
				{/if}

				{#if !hasContent}
					<p class="text-muted-foreground text-xs">
						No documentation yet.{#if inApp && canEdit}{" "}Use Edit to add some.{/if}
					</p>
				{/if}

				{#if source?.pulls?.length}
					<div class="flex flex-col gap-1">
						<span class="text-muted-foreground text-xs font-medium">
							Open pull {source.pulls.length === 1 ? "request" : "requests"}
						</span>
						<ul class="flex flex-col gap-1">
							{#each source.pulls as pr (pr.number)}
								<li class="rounded-md border text-xs">
									<details class="group">
										<summary class="hover:bg-muted flex cursor-pointer list-none items-start gap-1.5 rounded-md px-2.5 py-1.5 [&::-webkit-details-marker]:hidden">
											{#if pr.draft}
												<GitPullRequestDraftIcon class="text-muted-foreground mt-0.5 size-3.5 shrink-0" />
											{:else}
												<GitPullRequestIcon class="text-accent-green-fg dark:text-accent-green-fg-dark mt-0.5 size-3.5 shrink-0" />
											{/if}
											<span class="min-w-0 break-words">
												<span class="font-medium">{pr.title}</span>
												<span class="text-muted-foreground">
													#{pr.number}{#if pr.suggested_by ?? pr.author}{" "}· {pr.suggested_by ?? pr.author}{/if}{#if pr.draft}{" "}· draft{/if}{#if pr.change && pr.change !== "modified"}{" "}· {pr.change}{/if}
												</span>
											</span>
											<ChevronRightIcon class="mt-0.5 ml-auto size-3.5 shrink-0 transition-transform group-open:rotate-90" />
										</summary>
										<div class="flex flex-col gap-1.5 px-2.5 pt-1 pb-2">
											{#if pr.patch}
												<PatchView patch={pr.patch} />
											{:else}
												<p class="text-muted-foreground">This change cannot be shown here.</p>
											{/if}
										</div>
									</details>
								</li>
							{/each}
						</ul>
					</div>
				{:else if source?.pulls_error}
					<p class="text-muted-foreground text-xs">Open pull requests could not be listed.</p>
				{/if}

				{#if concept.notion_url}
					<div>
						<Button variant="outline" size="sm" href={concept.notion_url} target="_blank">
							Open in Notion <ExternalLinkIcon class="size-3.5" />
						</Button>
					</div>
				{/if}
			</div>
		{/if}
	</Card.Content>
</Card.Root>
