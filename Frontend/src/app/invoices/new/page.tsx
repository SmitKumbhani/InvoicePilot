import { InvoiceCreator } from "@/components/invoice-creator";
import { getItemGroups } from "@/lib/actions";

export const dynamic = "force-dynamic";

export default async function NewInvoicePage() {
  const groups = await getItemGroups();
  return <InvoiceCreator initialGroups={groups} />;
}
