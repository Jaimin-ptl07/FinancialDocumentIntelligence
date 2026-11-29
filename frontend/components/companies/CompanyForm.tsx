"use client";

/** Create a Company (UX2, #83), and edit one's name, CIN and sector. The CIN
 *  is checked here as it is typed, and by the backend again; aliases are
 *  added with the Company in one request, so a taken alias creates nothing. */

import { useMutation, useQueryClient } from "@tanstack/react-query";
import { useRouter } from "next/navigation";
import { useState } from "react";

import { Button } from "@/components/ui/Button";
import { Dialog } from "@/components/ui/Dialog";
import { Input } from "@/components/ui/Input";
import type { Company } from "@/lib/api/schema";
import { createCompany, updateCompany } from "@/lib/api/v1client";
import { isValidCin, normalizeCin } from "@/lib/filings";

const splitAliases = (text: string) =>
  [...new Set(text.split(/[,\n]/).map((a) => a.trim()).filter(Boolean))];

function useCompanyFields(initial?: Company) {
  const [name, setName] = useState(initial?.name ?? "");
  const [cin, setCin] = useState(initial?.cin ?? "");
  const [sector, setSector] = useState(initial?.sector ?? "");
  const [touched, setTouched] = useState(false);
  const cinError = touched && cin.trim() && !isValidCin(cin)
    ? "A CIN is 21 characters, like L17110MH1973PLC019786."
    : undefined;
  const nameError = touched && !name.trim() ? "A Company needs a name." : undefined;
  const valid = Boolean(name.trim()) && isValidCin(cin);
  return { name, setName, cin, setCin, sector, setSector, setTouched, cinError, nameError, valid };
}

/** The Companies header's "Create company" action. */
export function CreateCompanyButton() {
  const [open, setOpen] = useState(false);
  return (
    <>
      <Button variant="primary" onClick={() => setOpen(true)}>
        Create company
      </Button>
      {open ? <CreateCompanyDialog onClose={() => setOpen(false)} /> : null}
    </>
  );
}

export function CreateCompanyDialog({ onClose }: { onClose: () => void }) {
  const router = useRouter();
  const queryClient = useQueryClient();
  const f = useCompanyFields();
  const [aliases, setAliases] = useState("");
  const create = useMutation({
    mutationFn: () =>
      createCompany({
        name: f.name.trim(),
        cin: normalizeCin(f.cin),
        sector: f.sector.trim() || null,
        aliases: splitAliases(aliases),
      }),
    onSuccess: (company) => {
      void queryClient.invalidateQueries({ queryKey: ["companies"] });
      onClose();
      router.push(`/companies/${company.id}`);
    },
  });

  return (
    <Dialog
      open
      onClose={onClose}
      title="Create company"
      description="A Company is identified by its CIN. Reports you add to it are checked against the CIN they print."
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" form="create-company" busy={create.isPending} busyLabel="Creating">
            Create company
          </Button>
        </>
      }
    >
      <form
        id="create-company"
        aria-label="Create company"
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          f.setTouched(true);
          if (f.valid) create.mutate();
        }}
        style={{ display: "grid", gap: "var(--sp-4)" }}
      >
        <Input label="Name" value={f.name} onChange={(e) => f.setName(e.target.value)} error={f.nameError} required />
        <Input
          label="CIN"
          className="data"
          value={f.cin}
          onChange={(e) => f.setCin(e.target.value)}
          onBlur={() => f.setTouched(true)}
          placeholder="L17110MH1973PLC019786"
          hint="Corporate Identification Number, as printed in the annual report"
          error={f.cinError}
          required
        />
        <Input
          label="Aliases"
          value={aliases}
          onChange={(e) => setAliases(e.target.value)}
          placeholder="RIL, Reliance"
          hint="Other names it is known by, separated by commas"
        />
        <Input label="Sector" value={f.sector} onChange={(e) => f.setSector(e.target.value)} placeholder="Oil & gas" />
        {create.isError ? (
          <p role="alert" className="field-error">
            {(create.error as Error).message}
          </p>
        ) : null}
      </form>
    </Dialog>
  );
}

/** Edit a Company's name, CIN and sector from its header. */
export function EditCompanyDialog({ company, onClose }: { company: Company; onClose: () => void }) {
  const queryClient = useQueryClient();
  const f = useCompanyFields(company);
  const save = useMutation({
    mutationFn: () =>
      updateCompany(company.id, {
        name: f.name.trim(),
        cin: normalizeCin(f.cin),
        sector: f.sector.trim() || null,
      }),
    onSuccess: (updated) => {
      queryClient.setQueryData(["company", company.id], updated);
      void queryClient.invalidateQueries({ queryKey: ["companies"] });
      onClose();
    },
  });
  return (
    <Dialog
      open
      onClose={onClose}
      title="Edit company"
      footer={
        <>
          <Button onClick={onClose}>Cancel</Button>
          <Button variant="primary" type="submit" form="edit-company" busy={save.isPending} busyLabel="Saving">
            Save
          </Button>
        </>
      }
    >
      <form
        id="edit-company"
        aria-label="Edit company"
        noValidate
        onSubmit={(e) => {
          e.preventDefault();
          f.setTouched(true);
          if (f.valid) save.mutate();
        }}
        style={{ display: "grid", gap: "var(--sp-4)" }}
      >
        <Input label="Name" value={f.name} onChange={(e) => f.setName(e.target.value)} error={f.nameError} />
        <Input
          label="CIN"
          className="data"
          value={f.cin}
          onChange={(e) => f.setCin(e.target.value)}
          onBlur={() => f.setTouched(true)}
          error={f.cinError}
        />
        <Input label="Sector" value={f.sector} onChange={(e) => f.setSector(e.target.value)} />
        {save.isError ? (
          <p role="alert" className="field-error">
            {(save.error as Error).message}
          </p>
        ) : null}
      </form>
    </Dialog>
  );
}
