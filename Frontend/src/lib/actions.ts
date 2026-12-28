
"use server";

import { revalidatePath } from "next/cache";
import { API_BASE_URL, backendFetch } from "./backend-server";
import type {
  Invoice,
  Customer,
  Item,
  PriceHistoryEntry,
  InvoiceUpsertInput,
  LineItem,
  CustomerPayment,
  CustomerPaymentAllocation,
  CustomerPaymentSummary,
  CustomerPaymentsResponse,
  CreateCustomerPaymentInput,
  UpdateCustomerPaymentInput,
  SaleItem,
  InvoiceExportBundle,
  InvoiceImportResult,
} from "./types";

const toNumber = (value: unknown): number => {
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : 0;
};

const toOptionalNumber = (value: unknown): number | undefined => {
  if (value === undefined || value === null) {
    return undefined;
  }
  const parsed = Number(value);
  return Number.isFinite(parsed) ? parsed : undefined;
};

const toRecord = (value: unknown): Record<string, any> =>
  value && typeof value === "object" ? (value as Record<string, any>) : {};

const normalizeItem = (item: any): Item => ({
  id: String(item.id),
  name: String(item.name ?? ""),
  price: toNumber(item.price),
  purchasePrice: toOptionalNumber(item.purchasePrice ?? item.purchase_price) ?? 0,
  group_name: item.group_name ?? item.groupName ?? undefined,
});

const normalizeLineItem = (lineItem: any): LineItem => ({
  id: lineItem.id ? String(lineItem.id) : undefined,
  itemId: lineItem.itemId ?? lineItem.item_id ?? null,
  lineOrder: toOptionalNumber(lineItem.lineOrder ?? lineItem.line_order),
  group_name: lineItem.group_name ?? undefined,
  description: lineItem.description ?? lineItem.item_name ?? "",
  quantity: toNumber(lineItem.quantity),
  unitPrice: toNumber(lineItem.unitPrice ?? lineItem.unit_price),
  itemName: lineItem.itemName ?? lineItem.item_name ?? undefined,
});

const normalizeInvoice = (invoice: any): Invoice => {
  const customer = invoice.customer ?? {};
  const customerId = String(invoice.customerId ?? customer.id ?? "");

  return {
    id: String(invoice.id),
    invoiceNumber: String(invoice.invoiceNumber ?? invoice.invoice_number ?? ""),
    customer: {
      id: String(customer.id ?? customerId),
      name: String(customer.name ?? ""),
      phone: String(customer.phone ?? ""),
    },
    customerId,
    issueDate: invoice.issueDate ?? invoice.issue_date ?? "",
    status: (invoice.status ?? "pending") as Invoice["status"],
    lineItems: Array.isArray(invoice.lineItems)
      ? invoice.lineItems.map(normalizeLineItem)
      : [],
    total: toNumber(invoice.total),
    amountPaid: toNumber(invoice.amountPaid ?? invoice.amount_paid),
    previousBalanceDue: toOptionalNumber(
      invoice.previousBalanceDue ?? invoice.previous_balance_due
    ),
    createdAt: invoice.createdAt ?? invoice.created_at,
    updatedAt: invoice.updatedAt ?? invoice.updated_at,
  };
};

const normalizePriceHistory = (entry: any): PriceHistoryEntry => ({
  unitPrice: toNumber(entry.unitPrice ?? entry.unit_price),
  issueDate: entry.issueDate ?? entry.issue_date ?? "",
  itemName: entry.itemName ?? entry.item_name ?? undefined,
});

const normalizeCustomerPaymentAllocation = (allocation: any): CustomerPaymentAllocation => ({
  id: allocation.id ? String(allocation.id) : undefined,
  invoiceId: String(allocation.invoiceId ?? allocation.invoice_id ?? ""),
  invoiceNumber: allocation.invoiceNumber ?? allocation.invoice_number ?? undefined,
  allocatedAmount: toNumber(
    allocation.allocatedAmount ?? allocation.allocated_amount ?? allocation.amount
  ),
  invoiceTotal: toOptionalNumber(allocation.invoiceTotal ?? allocation.invoice_total),
  invoiceAmountPaidBefore: toOptionalNumber(
    allocation.invoiceAmountPaidBefore ?? allocation.invoice_amount_paid_before
  ),
  invoiceAmountPaidAfter: toOptionalNumber(
    allocation.invoiceAmountPaidAfter ?? allocation.invoice_amount_paid_after
  ),
  invoiceRemainingBefore: toOptionalNumber(
    allocation.invoiceRemainingBefore ?? allocation.invoice_remaining_before
  ),
  invoiceRemainingAfter: toOptionalNumber(
    allocation.invoiceRemainingAfter ?? allocation.invoice_remaining_after
  ),
});

const normalizeCustomerPayment = (payment: any): CustomerPayment => ({
  id: String(payment.id ?? payment.paymentId ?? payment.payment_id ?? ""),
  customerId: String(payment.customerId ?? payment.customer_id ?? ""),
  amount: toNumber(payment.amount),
  paymentDate: payment.paymentDate ?? payment.payment_date ?? "",
  note: payment.note ?? undefined,
  allocations: Array.isArray(payment.allocations)
    ? payment.allocations.map(normalizeCustomerPaymentAllocation)
    : Array.isArray(payment.paymentAllocations)
      ? payment.paymentAllocations.map(normalizeCustomerPaymentAllocation)
      : Array.isArray(payment.payment_allocations)
        ? payment.payment_allocations.map(normalizeCustomerPaymentAllocation)
        : [],
  createdAt: payment.createdAt ?? payment.created_at,
  updatedAt: payment.updatedAt ?? payment.updated_at,
});

const normalizeCustomerPaymentSummary = (summary: any): CustomerPaymentSummary | undefined => {
  if (!summary || typeof summary !== "object") {
    return undefined;
  }

  const nestedCredit = toRecord(summary.customerCredit ?? summary.customer_credit);
  const resolvedTotalUnallocated =
    summary.totalUnallocated ??
    summary.total_unallocated ??
    nestedCredit.totalUnallocated ??
    nestedCredit.total_unallocated;
  const resolvedCustomerCredit =
    summary.customerCreditValue ??
    summary.customer_credit_value ??
    summary.customerCredit ??
    summary.customer_credit ??
    nestedCredit.amount ??
    nestedCredit.value ??
    nestedCredit.totalUnallocated ??
    nestedCredit.total_unallocated;

  return {
    pendingAmount: toOptionalNumber(summary.pendingAmount ?? summary.pending_amount),
    outstandingAmount: toOptionalNumber(summary.outstandingAmount ?? summary.outstanding_amount),
    totalOutstanding: toOptionalNumber(summary.totalOutstanding ?? summary.total_outstanding),
    totalPaid: toOptionalNumber(summary.totalPaid ?? summary.total_paid),
    totalAllocated: toOptionalNumber(summary.totalAllocated ?? summary.total_allocated),
    totalUnallocated: toOptionalNumber(resolvedTotalUnallocated),
    availableCredit: toOptionalNumber(summary.availableCredit ?? summary.available_credit),
    creditBalance: toOptionalNumber(summary.creditBalance ?? summary.credit_balance),
    customerCredit: toOptionalNumber(resolvedCustomerCredit),
  };
};

const normalizeCustomerPaymentsResponse = (payload: any): CustomerPaymentsResponse => {
  const root = toRecord(payload);
  const dataRoot = toRecord(root.data);
  const rootSummaryFallbackRaw = {
    pendingAmount: root.pendingAmount ?? root.pending_amount,
    outstandingAmount: root.outstandingAmount ?? root.outstanding_amount,
    totalOutstanding: root.totalOutstanding ?? root.total_outstanding,
    totalPaid: root.totalPaid ?? root.total_paid,
    totalAllocated: root.totalAllocated ?? root.total_allocated,
    totalUnallocated: root.totalUnallocated ?? root.total_unallocated,
    availableCredit: root.availableCredit ?? root.available_credit,
    creditBalance: root.creditBalance ?? root.credit_balance,
    customerCredit: root.customerCredit ?? root.customer_credit,
  };
  const rootSummaryFallback = Object.values(rootSummaryFallbackRaw).some(
    (value) => value !== undefined && value !== null
  )
    ? rootSummaryFallbackRaw
    : undefined;

  const paymentsRaw = Array.isArray(payload)
    ? payload
    : Array.isArray(root.payments)
      ? root.payments
      : Array.isArray(dataRoot.payments)
        ? dataRoot.payments
        : Array.isArray(root.data)
        ? root.data
        : [];

  const summaryRaw =
    root.summary ??
    dataRoot.summary ??
    root.customerSummary ??
    dataRoot.customerSummary ??
    root.customer_summary ??
    dataRoot.customer_summary ??
    root.creditSummary ??
    dataRoot.creditSummary ??
    root.credit_summary ??
    dataRoot.credit_summary ??
    root.customerCreditSummary ??
    dataRoot.customerCreditSummary ??
    root.customer_credit_summary ??
    dataRoot.customer_credit_summary ??
    rootSummaryFallback ??
    undefined;

  return {
    payments: paymentsRaw.map(normalizeCustomerPayment),
    summary: normalizeCustomerPaymentSummary(summaryRaw),
  };
};

const normalizeSingleCustomerPayment = (
  payload: any,
  paymentIdHint?: string
): CustomerPayment => {
  const root = toRecord(payload);
  const directPayment = root.payment ?? root.data;
  if (directPayment) {
    return normalizeCustomerPayment(directPayment);
  }

  const listResponse = normalizeCustomerPaymentsResponse(payload);
  const matchedPayment = paymentIdHint
    ? listResponse.payments.find((payment) => payment.id === paymentIdHint)
    : listResponse.payments[0];

  if (!matchedPayment) {
    throw new Error("Payment response did not include a payment record");
  }

  return matchedPayment;
};

const extractBackendErrorMessage = async (
  res: Response,
  fallback: string
): Promise<string> => {
  const body = await res.json().catch(() => null);
  if (!body || typeof body !== "object") {
    return `${fallback} (HTTP ${res.status})`;
  }
  const err = typeof body.error === "string" ? body.error.trim() : "";
  const msg = typeof body.message === "string" ? body.message.trim() : "";
  if (err && msg && err !== msg) {
    return `${err}: ${msg}`;
  }
  return msg || err || `${fallback} (HTTP ${res.status})`;
};

export async function getInvoices(
  status?: "all" | Invoice["status"],
  customerId?: string
): Promise<Invoice[]> {
  const url = new URL(`${API_BASE_URL}/invoices`);
  if (customerId) {
    url.searchParams.append("customerId", customerId);
  }
  const res = await backendFetch(url.toString());
  if (!res.ok) {
    throw new Error("Failed to fetch invoices");
  }
  const payload = await res.json();
  const invoices = Array.isArray(payload) ? payload.map(normalizeInvoice) : [];
  invoices.sort((a, b) => {
    const createdDelta =
      new Date(b.createdAt ?? 0).getTime() - new Date(a.createdAt ?? 0).getTime();
    if (createdDelta !== 0) {
      return createdDelta;
    }

    const issueDelta =
      new Date(b.issueDate ?? 0).getTime() - new Date(a.issueDate ?? 0).getTime();
    if (issueDelta !== 0) {
      return issueDelta;
    }

    return String(b.id).localeCompare(String(a.id));
  });

  if (status && status !== "all") {
    return invoices.filter((inv) => inv.status === status);
  }
  return invoices;
}

export async function getInvoiceById(invoiceId: string): Promise<Invoice | undefined> {
  const res = await backendFetch(`${API_BASE_URL}/invoices/${invoiceId}`);
  if (!res.ok) {
    return undefined;
  }

  const payload = await res.json();
  return normalizeInvoice(payload);
}

export async function getCustomers(): Promise<Customer[]> {
  const res = await backendFetch(`${API_BASE_URL}/customers`, { cache: "no-store" });
  if (!res.ok) {
    throw new Error("Failed to fetch customers");
  }
  return res.json();
}

export type CustomerCredit = {
  customerId: string;
  customerCredit: number;
};

/**
 * Bulk credit lookup for all customers in one backend call, replacing
 * one getCustomerPayments() request per customer.
 */
export async function getCustomerCredits(): Promise<CustomerCredit[]> {
  const res = await backendFetch(`${API_BASE_URL}/customers/credits`, {
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error("Failed to fetch customer credits");
  }
  const payload = await res.json();
  if (!Array.isArray(payload)) {
    return [];
  }
  return payload.map((entry: any) => ({
    customerId: String(entry.customerId ?? entry.customer_id ?? ""),
    customerCredit: Math.max(
      toNumber(entry.customerCredit ?? entry.customer_credit),
      0
    ),
  }));
}

export async function getItems(): Promise<Item[]> {
  const res = await backendFetch(`${API_BASE_URL}/items`, { cache: "no-store" });
  if (!res.ok) {
    throw new Error("Failed to fetch items");
  }
  const payload = await res.json();
  return Array.isArray(payload) ? payload.map(normalizeItem) : [];
}

export async function getItemPriceHistory(
  itemId: string,
  customerId: string
): Promise<PriceHistoryEntry[]> {
  const res = await backendFetch(`${API_BASE_URL}/items/${itemId}/history?customerId=${customerId}`);
  if (!res.ok) {
    return [];
  }

  const payload = await res.json();
  return Array.isArray(payload) ? payload.map(normalizePriceHistory) : [];
}

export async function createInvoice(
  invoiceData: InvoiceUpsertInput
) {
  const res = await backendFetch(`${API_BASE_URL}/invoices`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(invoiceData),
  });

  if (!res.ok) {
    throw new Error("Failed to create invoice");
  }

  revalidatePath("/");
  revalidatePath("/customers");
  return res.json();
}

export async function updateInvoice(
  invoiceId: string,
  invoiceData: InvoiceUpsertInput
): Promise<Invoice> {
  const res = await backendFetch(`${API_BASE_URL}/invoices/${invoiceId}`, {
    method: 'PUT',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(invoiceData),
  });

  if (!res.ok) {
    throw new Error("Failed to update invoice");
  }

  revalidatePath("/");
  revalidatePath("/customers");
  revalidatePath(`/invoices/${invoiceId}`);

  const payload = await res.json();
  return normalizeInvoice(payload.invoice ?? payload);
}

export async function createCustomerPayment(
  customerId: string,
  paymentData: CreateCustomerPaymentInput
): Promise<CustomerPayment> {
  const res = await backendFetch(`${API_BASE_URL}/customers/${customerId}/payments`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(paymentData),
  });

  if (!res.ok) {
    throw new Error(await extractBackendErrorMessage(res, "Failed to create customer payment"));
  }

  revalidatePath("/");
  revalidatePath("/customers");

  const payload = await res.json();
  return normalizeSingleCustomerPayment(payload);
}

export async function getCustomerPayments(
  customerId: string
): Promise<CustomerPaymentsResponse> {
  const res = await backendFetch(`${API_BASE_URL}/customers/${customerId}/payments`);
  if (!res.ok) {
    throw new Error("Failed to fetch customer payments");
  }

  const payload = await res.json();
  return normalizeCustomerPaymentsResponse(payload);
}

export async function updateCustomerPayment(
  customerId: string,
  paymentId: string,
  paymentData: UpdateCustomerPaymentInput
): Promise<CustomerPayment> {
  const paymentsBaseUrl = `${API_BASE_URL}/customers/${customerId}/payments`;
  const updateHeaders = {
    "Content-Type": "application/json",
  };
  let res = await backendFetch(`${paymentsBaseUrl}/${paymentId}`, {
    method: "PUT",
    headers: updateHeaders,
    body: JSON.stringify(paymentData),
  });

  if (!res.ok && (res.status === 404 || res.status === 405)) {
    res = await backendFetch(paymentsBaseUrl, {
      method: "PUT",
      headers: updateHeaders,
      body: JSON.stringify({
        ...paymentData,
        paymentId,
      }),
    });
  }

  if (!res.ok) {
    throw new Error(await extractBackendErrorMessage(res, "Failed to update customer payment"));
  }

  revalidatePath("/");
  revalidatePath("/customers");

  const payload = await res.json();
  return normalizeSingleCustomerPayment(payload, paymentId);
}

export async function deleteCustomerPayment(
  customerId: string,
  paymentId: string
): Promise<{ success: true }> {
  const paymentsBaseUrl = `${API_BASE_URL}/customers/${customerId}/payments`;
  let res = await backendFetch(`${paymentsBaseUrl}/${paymentId}`, {
    method: "DELETE",
  });

  if (!res.ok && (res.status === 404 || res.status === 405)) {
    res = await backendFetch(`${paymentsBaseUrl}?paymentId=${encodeURIComponent(paymentId)}`, {
      method: "DELETE",
    });
  }

  if (!res.ok && (res.status === 404 || res.status === 405)) {
    res = await backendFetch(paymentsBaseUrl, {
      method: "DELETE",
      headers: {
        "Content-Type": "application/json",
      },
      body: JSON.stringify({ paymentId }),
    });
  }

  if (!res.ok) {
    throw new Error(await extractBackendErrorMessage(res, "Failed to delete customer payment"));
  }

  revalidatePath("/");
  revalidatePath("/customers");

  return { success: true };
}

export async function createItem(itemData: {
  name: string;
  price: number;
  purchasePrice?: number;
  group_name?: string;
}) {
  const res = await backendFetch(`${API_BASE_URL}/items`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(itemData),
  });

  if (!res.ok) {
    throw new Error("Failed to create item");
  }

  revalidatePath("/items");
  revalidatePath("/invoices/new");

  return res.json();
}

export async function updateItem(itemId: string, itemData: {
    name: string;
    price: number;
    purchasePrice?: number;
    group_name?: string;
}) {
    const res = await backendFetch(`${API_BASE_URL}/items/${itemId}`, {
        method: 'PUT',
        headers: {
            'Content-Type': 'application/json',
        },
        body: JSON.stringify(itemData),
    });

    if (!res.ok) {
        throw new Error("Failed to update item");
    }

    revalidatePath("/items");
    revalidatePath("/invoices/new");
    revalidatePath("/"); 

    return res.json();
}

export type CsvImportItemPayload = {
  name: string;
  group_name?: string;
  selling_price: number;
  purchase_price?: number;
};

export type CsvImportResult = {
  inserted: number;
  updated: number;
  skipped: number;
  errors: string[];
};

export async function importItems(items: CsvImportItemPayload[]): Promise<CsvImportResult> {
  const res = await backendFetch(`${API_BASE_URL}/items/import`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ items }),
  });

  if (!res.ok) {
    throw new Error(await extractBackendErrorMessage(res, "Failed to import items"));
  }

  revalidatePath("/items");
  revalidatePath("/invoices/new");
  revalidatePath("/");

  return res.json();
}

export type CsvImportCustomerPayload = {
  name: string;
  phone: string;
};

export async function importCustomers(
  customers: CsvImportCustomerPayload[]
): Promise<CsvImportResult> {
  const res = await backendFetch(`${API_BASE_URL}/customers/import`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify({ customers }),
  });

  if (!res.ok) {
    throw new Error(await extractBackendErrorMessage(res, "Failed to import customers"));
  }

  revalidatePath("/customers");
  revalidatePath("/invoices/new");
  revalidatePath("/");

  return res.json();
}

export async function createCustomer(customerData: {
  name: string;
  phone: string;
}) {
  const res = await backendFetch(`${API_BASE_URL}/customers`, {
    method: 'POST',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(customerData),
  });

  if (!res.ok) {
    throw new Error("Failed to create customer");
  }
  
  revalidatePath("/customers");
  revalidatePath("/invoices/new");
  
  return res.json();
}

export async function updateCustomer(customerId: string, customerData: {
  name: string;
  phone: string;
}) {
  const res = await backendFetch(`${API_BASE_URL}/customers/${customerId}`, {
    method: 'PUT',
    headers: {
      'Content-Type': 'application/json',
    },
    body: JSON.stringify(customerData),
  });

  if (!res.ok) {
    throw new Error("Failed to update customer");
  }
  
  revalidatePath("/customers");
  revalidatePath("/");
  revalidatePath("/invoices/new");
  
  return res.json();
}

export async function deleteCustomer(customerId: string) {
  const res = await backendFetch(`${API_BASE_URL}/customers/${customerId}`, {
    method: 'DELETE',
  });

  if (!res.ok) {
    throw new Error("Failed to delete customer");
  }
  
  revalidatePath("/customers");
  revalidatePath("/");
  
  return { success: true };
}

export async function deleteInvoice(invoiceId: string) {
  const res = await backendFetch(`${API_BASE_URL}/invoices/${invoiceId}`, {
    method: 'DELETE',
  });

  if (!res.ok) {
    throw new Error("Failed to delete invoice");
  }
  
  revalidatePath("/");
  revalidatePath("/customers");
  
  return { success: true };
}

export async function exportInvoicesBundle(): Promise<InvoiceExportBundle> {
  const res = await backendFetch(`${API_BASE_URL}/invoices/export`, {
    cache: "no-store",
  });
  if (!res.ok) {
    throw new Error("Failed to export invoices");
  }
  return res.json();
}

export type DriveBackupResult = {
  ok: boolean;
  filename?: string;
  bytes?: number;
  counts?: Record<string, number>;
  error?: string;
};

export async function triggerDriveBackup(): Promise<DriveBackupResult> {
  const res = await backendFetch(`${API_BASE_URL}/backup/run`, {
    method: "POST",
    cache: "no-store",
  });
  const payload = (await res.json().catch(() => ({}))) as DriveBackupResult;
  if (!res.ok || !payload.ok) {
    throw new Error(payload.error || "Backup failed");
  }
  return payload;
}

export type RestorePreview = {
  ok: boolean;
  filename?: string;
  exportedAt?: string | null;
  counts?: Record<string, number>;
  error?: string;
};

export type RestoreResult = {
  ok: boolean;
  mode?: string;
  counts?: Record<string, number>;
  safetyBackup?: string;
  error?: string;
};

export type BackupStatus = {
  ok: boolean;
  hasBackup?: boolean;
  filename?: string;
  takenAt?: string;
  sizeBytes?: number;
  ageHours?: number;
  stale?: boolean;
  backupCount?: number;
  error?: string;
};

export async function getBackupStatus(): Promise<BackupStatus> {
  const res = await backendFetch(`${API_BASE_URL}/backup/status`, {
    cache: "no-store",
  });
  return (await res.json().catch(() => ({ ok: false }))) as BackupStatus;
}

export async function previewRestoreBackup(
  formData: FormData
): Promise<RestorePreview> {
  const res = await backendFetch(`${API_BASE_URL}/backup/restore/preview`, {
    method: "POST",
    body: formData,
    cache: "no-store",
  });
  const payload = (await res.json().catch(() => ({}))) as RestorePreview;
  if (!res.ok || !payload.ok) {
    throw new Error(payload.error || "Could not read backup file");
  }
  return payload;
}

export async function executeRestoreBackup(
  formData: FormData
): Promise<RestoreResult> {
  const res = await backendFetch(`${API_BASE_URL}/backup/restore`, {
    method: "POST",
    body: formData,
    cache: "no-store",
  });
  const payload = (await res.json().catch(() => ({}))) as RestoreResult;
  if (!res.ok || !payload.ok) {
    throw new Error(payload.error || "Restore failed");
  }
  return payload;
}

export async function importInvoicesBundle(
  bundle: InvoiceExportBundle
): Promise<InvoiceImportResult> {
  const res = await backendFetch(`${API_BASE_URL}/invoices/import`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
    },
    body: JSON.stringify(bundle),
  });

  if (!res.ok) {
    throw new Error(await extractBackendErrorMessage(res, "Failed to import invoices"));
  }

  revalidatePath("/");
  revalidatePath("/customers");
  revalidatePath("/dashboard");

  return res.json();
}

export async function getSales(): Promise<SaleItem[]> {
  const res = await backendFetch(`${API_BASE_URL}/sales`, { cache: 'no-store' });
  if (!res.ok) {
    throw new Error("Failed to fetch sales");
  }
  const payload = await res.json();
  return Array.isArray(payload) ? payload.map((sale: any) => ({
    ...sale,
    quantity: toNumber(sale.quantity),
    unitPrice: toNumber(sale.unitPrice),
    totalAmount: toNumber(sale.totalAmount)
  })) : [];
}

export async function searchCustomers(query: string): Promise<Customer[]> {
  const q = (query || "").trim();
  try {
    const url = new URL(`${API_BASE_URL}/customers/search`);
    if (q) url.searchParams.append("q", q);
    const res = await backendFetch(url.toString(), { cache: "no-store" });
    if (res.ok) {
      const payload = await res.json();
      return Array.isArray(payload) ? payload.map(normalizeItem) : [];
    }
    console.warn(`[Server Actions] GET /customers/search returned status ${res.status} ${res.statusText}. Using fallback...`);
  } catch (err) {
    console.warn("[Server Actions] Error connecting to /customers/search:", err, "Using fallback...");
  }

  // Fallback to /customers
  try {
    const res = await backendFetch(`${API_BASE_URL}/customers`, { cache: "no-store" });
    if (res.ok) {
      const allCustomers: Customer[] = await res.json();
      const lower = q.toLowerCase();
      const filtered = allCustomers
        .filter(
          (c) =>
            !lower ||
            c.name.toLowerCase().includes(lower) ||
            (c.phone && c.phone.includes(lower))
        )
        .slice(0, 20);
      console.log(`[Server Actions] Fallback searchCustomers returned ${filtered.length} customers.`);
      return filtered;
    }
    console.error(`[Server Actions] Fallback GET /customers returned status ${res.status} ${res.statusText}`);
  } catch (err) {
    console.error("[Server Actions] Fallback searchCustomers failed:", err);
  }

  return [];
}

export async function searchItems(query: string, group?: string): Promise<Item[]> {
  const q = (query || "").trim();
  const g = (group || "").trim();
  try {
    const url = new URL(`${API_BASE_URL}/items/search`);
    if (q) url.searchParams.append("q", q);
    if (g) url.searchParams.append("group", g);
    const res = await backendFetch(url.toString(), { cache: "no-store" });
    if (res.ok) {
      const payload = await res.json();
      return Array.isArray(payload) ? payload.map(normalizeItem) : [];
    }
    console.warn(`[Server Actions] GET /items/search returned status ${res.status} ${res.statusText}. Using fallback...`);
  } catch (err) {
    console.warn("[Server Actions] Error connecting to /items/search:", err, "Using fallback...");
  }

  // Fallback to /items
  try {
    const res = await backendFetch(`${API_BASE_URL}/items`, { cache: "no-store" });
    if (res.ok) {
      const rawItems = await res.json();
      const allItems: Item[] = Array.isArray(rawItems) ? rawItems.map(normalizeItem) : [];
      const lowerQ = q.toLowerCase();
      const filtered = allItems
        .filter((item) => {
          const matchesQ = !lowerQ || item.name.toLowerCase().includes(lowerQ);
          const itemGroup = (item.group_name || "Uncategorized").trim();
          const matchesG = !g || itemGroup === g;
          return matchesQ && matchesG;
        })
        .slice(0, 20);
      console.log(`[Server Actions] Fallback searchItems returned ${filtered.length} items.`);
      return filtered;
    }
    console.error(`[Server Actions] Fallback GET /items returned status ${res.status} ${res.statusText}`);
  } catch (err) {
    console.error("[Server Actions] Fallback searchItems failed:", err);
  }

  return [];
}

export async function getItemGroups(): Promise<string[]> {
  try {
    const res = await backendFetch(`${API_BASE_URL}/items/groups`, { cache: "no-store" });
    if (res.ok) {
      const groups = await res.json();
      if (Array.isArray(groups) && groups.length > 0) {
        console.log(`[Server Actions] getItemGroups() fetched ${groups.length} groups from /items/groups:`, groups);
        return groups;
      }
    }
    console.warn(`[Server Actions] GET /items/groups returned status ${res.status} ${res.statusText}. Using fallback...`);
  } catch (err) {
    console.warn("[Server Actions] Failed to fetch /items/groups:", err, "Using fallback...");
  }

  // Fallback to /items which is guaranteed to exist on all backend versions
  try {
    const res = await backendFetch(`${API_BASE_URL}/items`, { cache: "no-store" });
    if (res.ok) {
      const items = await res.json();
      const groups = Array.from(
        new Set(
          items
            .map((i: any) => (i.group_name || i.groupName || "").trim())
            .filter((g: string) => g.length > 0)
        )
      ) as string[];
      if (groups.length > 0) {
        console.log(`[Server Actions] Fallback getItemGroups extracted ${groups.length} groups from /items:`, groups);
        return groups.sort();
      }
    }
    console.error(`[Server Actions] Fallback GET /items returned status ${res.status} ${res.statusText}`);
  } catch (err) {
    console.error("[Server Actions] Fallback to /items failed:", err);
  }

  console.warn("[Server Actions] No groups found in database. Defaulting to ['Uncategorized'].");
  return ["Uncategorized"];
}
