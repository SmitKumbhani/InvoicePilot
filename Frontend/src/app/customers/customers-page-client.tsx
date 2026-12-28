"use client";

import { useMemo, useRef, useState } from "react";
import { useRouter } from "next/navigation";
import { CustomerClient } from "@/components/customer-client";
import { Button } from "@/components/ui/button";
import { Download, PlusCircle, Search, Upload } from "lucide-react";
import dynamic from "next/dynamic";

const CustomerDialog = dynamic(
  () => import("@/components/customer-dialog").then((m) => m.CustomerDialog),
  { ssr: false }
);
import { Input } from "@/components/ui/input";
import { useApi } from "@/lib/api";
import { useToast } from "@/hooks/use-toast";
import { useDebounce } from "@/hooks/use-debounce";
import { parseCustomersCsv, serializeCustomersToCsv } from "@/lib/customer-csv";
import { triggerCsvDownload } from "@/lib/csv-utils";
import type { Customer, Invoice } from "@/lib/types";

type CustomerWithPending = Customer & {
  pendingAmount: number;
  customerCredit: number;
  invoices: Invoice[];
};

export default function CustomersPageClient({
  customers,
  totals,
}: {
  customers: CustomerWithPending[];
  totals: { pendingAmount: number; customerCredit: number };
}) {
  const router = useRouter();
  const { getCustomers, importCustomers } = useApi();
  const { toast } = useToast();
  const fileInputRef = useRef<HTMLInputElement>(null);

  const [isCustomerDialogOpen, setIsCustomerDialogOpen] = useState(false);
  const [searchTerm, setSearchTerm] = useState("");
  const debouncedSearchTerm = useDebounce(searchTerm, 200);
  const [isImporting, setIsImporting] = useState(false);

  const filteredCustomers = useMemo(() => {
    return customers.filter(
      (customer) =>
        customer.name.toLowerCase().includes(debouncedSearchTerm.toLowerCase()) ||
        customer.phone.toLowerCase().includes(debouncedSearchTerm.toLowerCase())
    );
  }, [customers, debouncedSearchTerm]);

  const handleExportCsv = async () => {
    try {
      const latestCustomers = await getCustomers();
      const csvText = serializeCustomersToCsv(latestCustomers);
      const today = new Date().toISOString().slice(0, 10);
      triggerCsvDownload(`customers_export_${today}.csv`, csvText);

      toast({
        title: "CSV Exported",
        description: `Exported ${latestCustomers.length} customer(s).`,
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
      const { customers: parsedCustomers, errors } = parseCustomersCsv(text);

      if (parsedCustomers.length === 0) {
        toast({
          variant: "destructive",
          title: "Import Failed",
          description: errors[0] || "No valid customers found in CSV.",
        });
        return;
      }

      const result = await importCustomers(parsedCustomers);
      router.refresh();

      const totalSkipped = errors.length + (result.skipped ?? 0);
      toast({
        title: "CSV Import Complete",
        description: `Added ${result.inserted}, updated ${result.updated}${totalSkipped > 0 ? `, skipped ${totalSkipped}` : ""}.`,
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
        accept=".csv,text/csv"
        className="hidden"
        onChange={handleFileChange}
      />
      <div className="flex flex-col sm:flex-row sm:items-center justify-between gap-4">
        <div>
          <h1 className="text-3xl font-bold font-headline tracking-tight">Customers</h1>
          <p className="text-muted-foreground">
            Manage customer balances and view their invoices.
          </p>
        </div>
        <div className="flex flex-wrap gap-2">
          <Button variant="outline" onClick={handleExportCsv}>
            <Download className="mr-2 h-4 w-4" />
            Export CSV
          </Button>
          <Button variant="outline" onClick={handleImportClick} disabled={isImporting}>
            <Upload className="mr-2 h-4 w-4" />
            {isImporting ? "Importing..." : "Import CSV"}
          </Button>
          <Button onClick={() => setIsCustomerDialogOpen(true)}>
            <PlusCircle className="mr-2 h-4 w-4" />
            Add New Customer
          </Button>
        </div>
      </div>
      <div className="relative">
        <Search className="absolute left-2.5 top-2.5 h-4 w-4 text-muted-foreground" />
        <Input
          type="search"
          placeholder="Search customers by name or phone..."
          className="pl-8"
          value={searchTerm}
          onChange={(e) => setSearchTerm(e.target.value)}
        />
      </div>
      <CustomerClient
        customers={filteredCustomers}
        totals={totals}
        onCustomerUpdate={() => {
          // No-op: Server Actions automatically revalidate the path
        }}
      />
      {isCustomerDialogOpen && (
      <CustomerDialog
        open={isCustomerDialogOpen}
        onOpenChange={setIsCustomerDialogOpen}
        onCustomerUpdate={() => {
          // No-op: Server Actions automatically revalidate the path
        }}
      />
      )}
    </div>
  );
}
