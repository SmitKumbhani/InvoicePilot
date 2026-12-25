import {
  getCustomers,
  getInvoices,
  getCustomerCredits,
  getCustomerPayments,
  type CustomerCredit,
} from "@/lib/actions";
import CustomersPageClient from "./customers-page-client";

export const dynamic = "force-dynamic";

/**
 * Fallback used only if the bulk credits endpoint is unavailable
 * (e.g. frontend deployed before the backend): the old per-customer
 * payments lookup.
 */
async function fetchCustomerCreditsFallback(
  customerIds: string[]
): Promise<CustomerCredit[]> {
  return Promise.all(
    customerIds.map(async (customerId) => {
      try {
        const payments = await getCustomerPayments(customerId);
        const creditValue =
          payments.summary?.customerCredit ??
          payments.summary?.availableCredit ??
          payments.summary?.creditBalance ??
          payments.summary?.totalUnallocated ??
          0;
        return {
          customerId,
          customerCredit: Math.max(Number(creditValue) || 0, 0),
        };
      } catch {
        return { customerId, customerCredit: 0 };
      }
    })
  );
}

export default async function CustomersPage() {
  // Three parallel calls total, regardless of customer count: customers,
  // invoices, and one bulk credits lookup for everyone.
  const [customerList, invoiceList, bulkCredits] = await Promise.all([
    getCustomers(),
    getInvoices(),
    getCustomerCredits().catch(() => null),
  ]);

  const customerCredits =
    bulkCredits ??
    (await fetchCustomerCreditsFallback(
      customerList.map((customer) => customer.id)
    ));

  const customerCreditMap = new Map(
    customerCredits.map((entry) => [entry.customerId, entry.customerCredit])
  );

  const customerData = customerList.map((customer) => {
    const customerInvoices = invoiceList.filter(
      (inv) => inv.customerId === customer.id && inv.status !== "paid"
    );
    const pendingAmount = customerInvoices.reduce(
      (acc, inv) => acc + Math.max(inv.total - inv.amountPaid, 0),
      0
    );
    return {
      ...customer,
      pendingAmount,
      customerCredit: customerCreditMap.get(customer.id) ?? 0,
      invoices: customerInvoices,
    };
  });

  const totals = customerData.reduce(
    (acc, customer) => {
      acc.pendingAmount += Math.max(customer.pendingAmount || 0, 0);
      acc.customerCredit += Math.max(customer.customerCredit || 0, 0);
      return acc;
    },
    { pendingAmount: 0, customerCredit: 0 }
  );

  return <CustomersPageClient customers={customerData} totals={totals} />;
}
