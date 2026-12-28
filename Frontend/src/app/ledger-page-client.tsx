"use client";

import { LedgerClient } from "@/components/ledger-client";
import { CloudUpload, Download, Loader2, Search, Upload } from "lucide-react";
import Link from "next/link";
import { useRouter } from "next/navigation";
import { Button } from "@/components/ui/button";
import { useState, useMemo, useRef } from "react";
import type { Invoice, InvoiceExportBundle } from "@/lib/types";
import { Input } from "@/components/ui/input";
import { useApi } from "@/lib/api";
import { useToast } from "@/hooks/use-toast";
import { useDebounce } from "@/hooks/use-debounce";
import { triggerFileDownload } from "@/lib/csv-utils";
import dynamic from "next/dynamic";

const BackupStatusChip = dynamic(
  () =>
    import("@/components/backup-status-chip").then(
      (mod) => mod.BackupStatusChip
    ),
  { ssr: false }
);

const RestoreBackupDialog = dynamic(
  () =>
    import("@/components/restore-backup-dialog").then(
      (mod) => mod.RestoreBackupDialog
    ),
  { ssr: false }
);

export default function LedgerPageClient({ invoices }: { invoices: Invoice[] }) {
  const router = useRouter();
  const { exportInvoicesBundle, importInvoicesBundle, triggerDriveBackup } = useApi();
  const { toast } = useToast();
  const fileInputRef = useRef<HTMLInputElement>(null);

  const [searchTerm, setSearchTerm] = useState("");
  const debouncedSearchTerm = useDebounce(searchTerm, 200);
  const [isImporting, setIsImporting] = useState(false);
  const [isBackingUp, setIsBackingUp] = useState(false);
  const [backupRefreshKey, setBackupRefreshKey] = useState(0);

  const filteredInvoices = useMemo(() => {
    return invoices?.filter((invoice) => {
      const invoiceNumber = invoice.invoiceNumber?.toLowerCase() || "";
      const customerName = invoice.customer?.name?.toLowerCase() || "";
      const lowerCaseSearchTerm = debouncedSearchTerm.toLowerCase();

      return (
        invoiceNumber.includes(lowerCaseSearchTerm) ||
        customerName.includes(lowerCaseSearchTerm)
      );
    });
  }, [invoices, debouncedSearchTerm]);

  const handleExportJson = async () => {
    try {
      const bundle = await exportInvoicesBundle();
      const today = new Date().toISOString().slice(0, 10);
      triggerFileDownload(
        `invoices_export_${today}.json`,
        JSON.stringify(bundle, null, 2),
        "application/json;charset=utf-8;"
      );

      toast({
        title: "Invoices Exported",
        description: `Exported ${bundle.invoices.length} invoice(s) and ${bundle.payments.length} payment(s).`,
      });
    } catch (error) {
      const message = error instanceof Error ? error.message : "Unknown error";
      toast({
        variant: "destructive",
        title: "Export Failed",
        description: message,
      });
    }
  };

  const handleBackupToDrive = async () => {
    setIsBackingUp(true);
    try {
      const result = await triggerDriveBackup();
      const counts = result.counts || {};
      setBackupRefreshKey((key) => key + 1);
      toast({
        title: "Backup Saved to Google Drive",
        description: `${result.filename} • ${counts.invoices ?? 0} invoice(s), ${counts.customers ?? 0} customer(s), ${counts.items ?? 0} item(s).`,
      });
    } catch (error) {
      const message = error instanceof Error ? error.message : "Unknown error";
      toast({
        variant: "destructive",
        title: "Backup Failed",
        description: message,
      });
    } finally {
      setIsBackingUp(false);
    }
  };

  const handleImportClick = () => {
    fileInputRef.current?.click();
  };

  const handleFileChange = async (event: React.ChangeEvent<HTMLInputElement>) => {
    const file = event.target.files?.[0];
    event.target.value = "";
    if (!file) return;

    setIsImporting(true);
    try {
      const text = await file.text();
      const parsed = JSON.parse(text) as Partial<InvoiceExportBundle>;
      if (!parsed || !Array.isArray(parsed.invoices) || !Array.isArray(parsed.payments)) {
        toast({
          variant: "destructive",
          title: "Import Failed",
          description: 'Invalid JSON file. Expected an export bundle containing "invoices" and "payments" arrays.',
        });
        return;
      }

      const result = await importInvoicesBundle({
        version: typeof parsed.version === "number" ? parsed.version : 1,
        exportedAt: parsed.exportedAt,
        invoices: parsed.invoices,
        payments: parsed.payments,
      });
      router.refresh();

      if (
        result.invoicesInserted === 0 &&
        result.invoicesUpdated === 0 &&
        result.paymentsInserted === 0 &&
        result.errors.length > 0
      ) {
        toast({
          variant: "destructive",
          title: "Import Failed",
          description: result.errors[0],
        });
        return;
      }

      const parts = [
        `Invoices: +${result.invoicesInserted} / ~${result.invoicesUpdated}`,
        `Payments: +${result.paymentsInserted}`,
      ];
      if (result.skipped > 0) {
        parts.push(`Skipped: ${result.skipped}`);
      }

      toast({
        title: "Invoices Import Complete",
        description: parts.join(" • "),
      });
    } catch (error) {
      const message = error instanceof Error ? error.message : "Unknown error";
      toast({
        variant: "destructive",
        title: "Import Failed",
        description: message,
      });
    } finally {
      setIsImporting(false);
    }
  };

  return (
    <div className="flex flex-col gap-8">
      <input
        ref={fileInputRef}
        type="file"
        accept=".json,application/json"
        className="hidden"
        onChange={handleFileChange}
      />
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold font-headline tracking-tight">Ledger</h1>
          <p className="text-muted-foreground">
            Track and manage all your invoices.
          </p>
        </div>
        <div className="flex flex-wrap items-center gap-2">
          <BackupStatusChip refreshKey={backupRefreshKey} />
          <Button variant="outline" onClick={handleExportJson}>
            <Download className="mr-2 h-4 w-4" />
            Export JSON
          </Button>
          <Button variant="outline" onClick={handleBackupToDrive} disabled={isBackingUp}>
            {isBackingUp ? (
              <Loader2 className="mr-2 h-4 w-4 animate-spin" />
            ) : (
              <CloudUpload className="mr-2 h-4 w-4" />
            )}
            {isBackingUp ? "Backing up..." : "Backup to Drive"}
          </Button>
          <Button variant="outline" onClick={handleImportClick} disabled={isImporting}>
            <Upload className="mr-2 h-4 w-4" />
            {isImporting ? "Importing..." : "Import JSON"}
          </Button>
          <RestoreBackupDialog />
          <Button asChild>
            <Link href="/invoices/new">New Invoice</Link>
          </Button>
        </div>
      </div>
      <div className="relative">
        <Search className="absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
        <Input
          type="search"
          placeholder="Search invoices by number or customer..."
          className="pl-8"
          value={searchTerm}
          onChange={(e) => setSearchTerm(e.target.value)}
        />
      </div>
      <LedgerClient invoices={filteredInvoices} onInvoiceUpdate={() => {}} />
    </div>
  );
}
