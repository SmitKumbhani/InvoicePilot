"use client"
import { useLoader } from "@/hooks/use-loader";
import * as serverActions from "./actions";
import { useKillSwitch } from "@/components/kill-switch-context";
import type {
  Customer,
  Item,
  Invoice,
  InvoiceUpsertInput,
  PriceHistoryEntry,
  CustomerPayment,
  CustomerPaymentsResponse,
  CreateCustomerPaymentInput,
  UpdateCustomerPaymentInput,
  InvoiceExportBundle,
  InvoiceImportResult,
} from "./types";

export const useApi = () => {
  const { showLoader, setLoaderProgress, hideLoader } = useLoader();
  const { enabled } = useKillSwitch();

  const wrapApi = async <T>(name: string, fn: () => Promise<T>, safeDefault?: T): Promise<T> => {
    showLoader();
    try {
      if (enabled) {
        console.warn(`[useApi] Safe mode active. Skipping ${name}.`);
        return safeDefault as T;
      }
      return await fn();
    } catch (error) {
      console.error(`[useApi Error in ${name}]:`, error);
      throw error;
    } finally {
      hideLoader();
    }
  };

  const runStreamingImport = async <T>(
    name: string,
    target: "items" | "customers" | "invoices",
    payload: unknown,
    initialMessage: string,
    safeDefault: T
  ): Promise<T> => {
    showLoader({ percent: 0, message: initialMessage });
    try {
      if (enabled) {
        console.warn(`[useApi] Safe mode active. Skipping ${name}.`);
        return safeDefault;
      }

      const res = await fetch(`/api/import/${target}`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify(payload),
      });

      if (!res.ok) {
        const errBody = await res.json().catch(() => null);
        throw new Error(errBody?.error || `Import failed with status ${res.status}`);
      }

      if (!res.body) {
        throw new Error("Streaming response body was not available.");
      }

      const reader = res.body.getReader();
      const decoder = new TextDecoder();
      let buffer = "";
      let finalResult: T | undefined;

      while (true) {
        const { done, value } = await reader.read();
        if (done) break;

        buffer += decoder.decode(value, { stream: true });
        const lines = buffer.split("\n");
        buffer = lines.pop() ?? "";

        for (const line of lines) {
          const trimmed = line.trim();
          if (!trimmed) continue;
          const event = JSON.parse(trimmed);
          if (event.type === "progress") {
            setLoaderProgress({
              percent: Number(event.percent ?? 0),
              message: event.message,
              processed: event.processed,
              total: event.total,
            });
          } else if (event.type === "done") {
            setLoaderProgress({
              percent: 100,
              message: "Import complete!",
            });
            finalResult = event.result as T;
          } else if (event.type === "error") {
            throw new Error(event.error || "Import failed");
          }
        }
      }

      const trailing = buffer.trim();
      if (trailing) {
        const event = JSON.parse(trailing);
        if (event.type === "done") {
          finalResult = event.result as T;
        } else if (event.type === "error") {
          throw new Error(event.error || "Import failed");
        }
      }

      if (finalResult === undefined) {
        throw new Error("Import ended without a completion result.");
      }

      return finalResult;
    } catch (error) {
      console.error(`[useApi Error in ${name}]:`, error);
      throw error;
    } finally {
      hideLoader();
    }
  };

  const getInvoices = async (status?: "all" | Invoice["status"], customerId?: string) => {
    return wrapApi("getInvoices", () => serverActions.getInvoices(status, customerId), [] as Invoice[]);
  };

  const getInvoiceById = async (invoiceId: string) => {
    return wrapApi("getInvoiceById", () => serverActions.getInvoiceById(invoiceId), undefined);
  };

  const getCustomers = async () => {
    return wrapApi("getCustomers", () => serverActions.getCustomers(), [] as Customer[]);
  };

  const getItems = async () => {
    return wrapApi("getItems", () => serverActions.getItems(), [] as Item[]);
  };

  const getItemPriceHistory = async (itemId: string, customerId: string) => {
    return wrapApi("getItemPriceHistory", () => serverActions.getItemPriceHistory(itemId, customerId), [] as PriceHistoryEntry[]);
  };

  const createInvoice = async (invoiceData: InvoiceUpsertInput) => {
    return wrapApi("createInvoice", () => serverActions.createInvoice(invoiceData), { status: "Safe mode active" });
  };

  const updateInvoice = async (invoiceId: string, invoiceData: InvoiceUpsertInput) => {
    return wrapApi("updateInvoice", () => serverActions.updateInvoice(invoiceId, invoiceData), { status: "Safe mode active" });
  };

  const createCustomerPayment = async (
    customerId: string,
    paymentData: CreateCustomerPaymentInput
  ) => {
    return wrapApi(
      "createCustomerPayment",
      () => serverActions.createCustomerPayment(customerId, paymentData),
      { status: "Safe mode active" } as any
    );
  };

  const getCustomerPayments = async (customerId: string) => {
    return wrapApi("getCustomerPayments", () => serverActions.getCustomerPayments(customerId), { customerId, payments: [], pendingAmount: 0, customerCredit: 0 } as CustomerPaymentsResponse);
  };

  const updateCustomerPayment = async (
    customerId: string,
    paymentId: string,
    paymentData: UpdateCustomerPaymentInput
  ) => {
    return wrapApi("updateCustomerPayment", () => serverActions.updateCustomerPayment(customerId, paymentId, paymentData), { status: "Safe mode active" } as any);
  };

  const deleteCustomerPayment = async (customerId: string, paymentId: string) => {
    return wrapApi("deleteCustomerPayment", () => serverActions.deleteCustomerPayment(customerId, paymentId), { message: "Safe mode active" });
  };

  const createItem = async (itemData: {
    name: string;
    price: number;
    purchasePrice?: number;
    group_name?: string;
  }) => {
    return wrapApi("createItem", () => serverActions.createItem(itemData), { status: "Safe mode active" } as any);
  };

  const updateItem = async (itemId: string, itemData: {
    name: string;
    price: number;
    purchasePrice?: number;
    group_name?: string;
  }) => {
    return wrapApi("updateItem", () => serverActions.updateItem(itemId, itemData), { status: "Safe mode active" } as any);
  };

  const importItems = async (items: serverActions.CsvImportItemPayload[]) => {
    return runStreamingImport<serverActions.CsvImportResult>(
      "importItems",
      "items",
      { items },
      `Starting import of ${items.length} item(s)...`,
      { inserted: 0, updated: 0, skipped: 0, errors: [] }
    );
  };

  const importCustomers = async (customers: serverActions.CsvImportCustomerPayload[]) => {
    return runStreamingImport<serverActions.CsvImportResult>(
      "importCustomers",
      "customers",
      { customers },
      `Starting import of ${customers.length} customer(s)...`,
      { inserted: 0, updated: 0, skipped: 0, errors: [] }
    );
  };

  const createCustomer = async (customerData: { name: string; phone: string }) => {
    return wrapApi("createCustomer", () => serverActions.createCustomer(customerData), { status: "Safe mode active" } as any);
  };

  const updateCustomer = async (customerId: string, customerData: { name: string; phone: string }) => {
    return wrapApi("updateCustomer", () => serverActions.updateCustomer(customerId, customerData), { status: "Safe mode active" } as any);
  };

  const deleteCustomer = async (customerId: string) => {
    return wrapApi("deleteCustomer", () => serverActions.deleteCustomer(customerId), { success: true });
  };

  const deleteInvoice = async (invoiceId: string) => {
    return wrapApi("deleteInvoice", () => serverActions.deleteInvoice(invoiceId), { success: true });
  };

  const exportInvoicesBundle = async () => {
    return wrapApi(
      "exportInvoicesBundle",
      () => serverActions.exportInvoicesBundle(),
      { version: 1, invoices: [], payments: [] } as InvoiceExportBundle
    );
  };

  const triggerDriveBackup = async () => {
    return wrapApi("triggerDriveBackup", () => serverActions.triggerDriveBackup());
  };

  const previewRestoreBackup = async (formData: FormData) => {
    return wrapApi("previewRestoreBackup", () =>
      serverActions.previewRestoreBackup(formData)
    );
  };

  const executeRestoreBackup = async (formData: FormData) => {
    return wrapApi("executeRestoreBackup", () =>
      serverActions.executeRestoreBackup(formData)
    );
  };

  const importInvoicesBundle = async (bundle: InvoiceExportBundle) => {
    return runStreamingImport<InvoiceImportResult>(
      "importInvoicesBundle",
      "invoices",
      bundle,
      `Starting import of ${bundle.invoices.length} invoice(s)...`,
      {
        invoicesInserted: 0,
        invoicesUpdated: 0,
        paymentsInserted: 0,
        paymentsSkipped: 0,
        skipped: 0,
        errors: [],
      }
    );
  };

  return {
    getInvoices,
    getInvoiceById,
    getCustomers,
    getItems,
    getItemPriceHistory,
    createInvoice,
    updateInvoice,
    createCustomerPayment,
    getCustomerPayments,
    updateCustomerPayment,
    deleteCustomerPayment,
    createItem,
    updateItem,
    importItems,
    importCustomers,
    createCustomer,
    updateCustomer,
    deleteCustomer,
    deleteInvoice,
    exportInvoicesBundle,
    importInvoicesBundle,
    triggerDriveBackup,
    previewRestoreBackup,
    executeRestoreBackup,
  };
};
