"use client";

/** Workspaces on the Companies list: which ones a Company is in, adding it
 *  to one or taking it out, and creating a new one. A Workspace is a saved
 *  group of Companies -- a filter on the list, never a gate (ADR-0014).
 *
 *  Membership is not on the list endpoint: it comes from one call per
 *  Workspace, made when a membership menu or a preview first needs it. */

import { useMutation, useQueries, useQuery, useQueryClient } from "@tanstack/react-query";
import { useState } from "react";

import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { Input } from "@/components/ui/Input";
import { MenuCheckboxItem, MenuLabel } from "@/components/ui/Menu";
import type { Workspace } from "@/lib/api/schema";
import { addToWorkspace, createWorkspace, getWorkspace, listWorkspaces, removeFromWorkspace } from "@/lib/api/v1client";
import { plainError } from "./data";

export const useWorkspaces = () => useQuery({ queryKey: ["workspaces"], queryFn: listWorkspaces });

export interface Membership {
  id: string;
  name: string;
  /** Undefined until that Workspace's members have loaded. */
  member: boolean | undefined;
}

/** The Workspaces there are, and whether this Company is in each. Adding
 *  and removing are optimistic: membership is a light, reversible choice. */
export function useMemberships(companyId: string) {
  const queryClient = useQueryClient();
  const list = useWorkspaces().data?.workspaces ?? [];
  const details = useQueries({
    queries: list.map((w) => ({ queryKey: ["workspace", w.id], queryFn: () => getWorkspace(w.id) })),
  });
  const memberships: Membership[] = list.map((w, i) => ({
    id: w.id,
    name: w.name,
    member: details[i]?.data ? details[i].data.companies.some((c) => c.id === companyId) : undefined,
  }));

  const toggle = useMutation({
    mutationFn: (v: { workspaceId: string; member: boolean }) =>
      v.member ? removeFromWorkspace(v.workspaceId, companyId) : addToWorkspace(v.workspaceId, companyId),
    onMutate: async (v) => {
      const key = ["workspace", v.workspaceId];
      await queryClient.cancelQueries({ queryKey: key });
      const previous = queryClient.getQueryData<Workspace>(key);
      queryClient.setQueryData<Workspace>(key, (old) =>
        old
          ? {
              ...old,
              companies: v.member
                ? old.companies.filter((c) => c.id !== companyId)
                : [...old.companies, { id: companyId, cin: "", name: "" }],
            }
          : old,
      );
      return { previous, key };
    },
    onError: (_e, _v, context) => {
      if (context) queryClient.setQueryData(context.key, context.previous);
    },
    onSettled: (_d, _e, v) => void queryClient.invalidateQueries({ queryKey: ["workspace", v.workspaceId] }),
  });

  return {
    memberships,
    toggle: (workspaceId: string, member: boolean) => toggle.mutate({ workspaceId, member }),
    error: toggle.isError ? (toggle.error as Error) : null,
  };
}

/** The body of a "Workspaces" menu for one Company: a tick per Workspace.
 *  Rendered only while the menu is open, so a closed menu asks for nothing. */
export function MembershipMenuItems({ companyId, companyName }: { companyId: string; companyName: string }) {
  const { memberships, toggle, error } = useMemberships(companyId);
  return (
    <>
      <MenuLabel>Workspaces with {companyName}</MenuLabel>
      {memberships.map((m) => (
        <MenuCheckboxItem
          key={m.id}
          checked={m.member === true}
          disabled={m.member === undefined}
          onCheckedChange={() => toggle(m.id, m.member === true)}
          // Stays open: a Company often goes into more than one.
          onSelect={(e) => e.preventDefault()}
        >
          {m.name}
        </MenuCheckboxItem>
      ))}
      {error ? (
        <p role="alert" className="max-w-56 px-2 py-1.5 text-xs text-negative">
          That change was not saved: {plainError(error)}
        </p>
      ) : null}
    </>
  );
}

/** Name a new Workspace. It starts empty and becomes the list's filter, so
 *  the next thing the reader sees is where to add Companies to it. */
export function NewWorkspaceDialog({ onClose, onCreated }: { onClose: () => void; onCreated: (workspace: Workspace) => void }) {
  const queryClient = useQueryClient();
  const [name, setName] = useState("");
  const [tried, setTried] = useState(false);
  const create = useMutation({
    mutationFn: () => createWorkspace(name.trim()),
    onSuccess: (workspace) => {
      queryClient.setQueryData(["workspace", workspace.id], workspace);
      void queryClient.invalidateQueries({ queryKey: ["workspaces"] });
      onCreated(workspace);
      onClose();
    },
  });
  return (
    <Dialog
      open
      onClose={onClose}
      title="New workspace"
      description="A workspace is a saved group of companies, such as a peer set or a coverage list. It narrows this list; it never hides a company from anyone."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" form="new-workspace" busy={create.isPending} busyLabel="Creating">
            Create workspace
          </Button>
        </>
      }
    >
      <form
        id="new-workspace"
        aria-label="New workspace"
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          setTried(true);
          if (name.trim()) create.mutate();
        }}
        className="flex flex-col gap-3"
      >
        <Input
          label="Name"
          value={name}
          onChange={(e) => setName(e.target.value)}
          placeholder="IT services peers"
          error={tried && !name.trim() ? "A workspace needs a name." : undefined}
          required
        />
        {create.isError ? (
          <p role="alert" className="text-sm text-negative">
            The workspace was not created: {plainError(create.error)}
          </p>
        ) : null}
      </form>
    </Dialog>
  );
}
