export type Customer = {
  id: string;
  name: string;
  phone: string;
};

export type Item = {
  id: string;
  name: string;
  price: number;
  purchasePrice?: number;
  group_name?: string;
};

export type LineItem = {
  id?: string;
  itemId?: string | null;
  lineOrder?: number;
  group_name?: string;
  description: string;
  quantity: number;
  unitPrice: number;
  itemName?: string;
};

export type InvoiceStatus = "paid" | "pending" | "draft" | "partially-paid";

export type Invoice = {
  id: string;
  invoiceNumber: string;
  customer: Customer;
  customerId: string;
  issueDate: string | Date;
  status: InvoiceStatus;
  lineItems: LineItem[];
  total: number;
  amountPaid: number;
  previousBalanceDue?: number;
  createdAt?: string | Date;
  updatedAt?: string | Date;
};

export type PriceHistoryEntry = {
  unitPrice: number;
  issueDate: string | Date;
  itemName?: string;
};

export type InvoiceUpsertInput = {
  customerId: string;
  issueDate: string;
  lineItems: LineItem[];
  status?: InvoiceStatus;
};

export type CustomerPaymentAllocation = {
  id?: string;
  invoiceId: string;
  invoiceNumber?: string;
  allocatedAmount: number;
  invoiceTotal?: number;
  invoiceAmountPaidBefore?: number;
  invoiceAmountPaidAfter?: number;
  invoiceRemainingBefore?: number;
  invoiceRemainingAfter?: number;
};

export type CustomerPayment = {
  id: string;
  customerId: string;
  amount: number;
  paymentDate: string | Date;
  note?: string;
  allocations: CustomerPaymentAllocation[];
  createdAt?: string | Date;
  updatedAt?: string | Date;
};

export type CustomerPaymentSummary = {
  pendingAmount?: number;
  outstandingAmount?: number;
  totalOutstanding?: number;
  totalPaid?: number;
  totalAllocated?: number;
  totalUnallocated?: number;
  availableCredit?: number;
  creditBalance?: number;
  customerCredit?: number;
};

export type CustomerPaymentsResponse = {
  payments: CustomerPayment[];
  summary?: CustomerPaymentSummary;
};

export type CreateCustomerPaymentInput = {
  amount: number;
  paymentDate: string;
  note?: string;
};

export type UpdateCustomerPaymentInput = {
  amount: number;
  paymentDate: string;
  note?: string;
};

export type SaleItem = {
  id: string;
  issueDate: string;
  status: InvoiceStatus;
  customerId: string;
  customerName: string;
  itemId: string | null;
  itemName: string;
  groupName: string | null;
  description: string;
  quantity: number;
  unitPrice: number;
  totalAmount: number;
  invoiceId: string;
  invoiceNumber: string;
};

export type ExportedLineItemRecord = {
  lineOrder: number;
  itemId?: string | null;
  itemName: string;
  groupName: string;
  description: string;
  quantity: number;
  unitPrice: number;
};

export type ExportedInvoiceRecord = {
  id?: string;
  invoiceNumber: string;
  customerId?: string;
  customerName: string;
  customerPhone: string;
  issueDate: string;
  status: InvoiceStatus;
  total?: number;
  amountPaid?: number;
  createdAt?: string | null;
  updatedAt?: string | null;
  lineItems: ExportedLineItemRecord[];
};

export type ExportedPaymentRecord = {
  id?: string;
  customerId?: string;
  customerName?: string;
  customerPhone: string;
  amount: number;
  paymentDate: string;
  note?: string | null;
  createdAt?: string | null;
};

export type InvoiceExportBundle = {
  version: number;
  exportedAt?: string;
  invoices: ExportedInvoiceRecord[];
  payments: ExportedPaymentRecord[];
};

export type InvoiceImportResult = {
  invoicesInserted: number;
  invoicesUpdated: number;
  paymentsInserted: number;
  paymentsSkipped: number;
  skipped: number;
  errors: string[];
};
