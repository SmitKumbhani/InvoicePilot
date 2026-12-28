
"use client";

import { useState, useEffect, useMemo, useRef } from "react";
import { useRouter } from "next/navigation";
import type { Item } from "@/lib/types";
import { Card, CardContent, CardHeader, CardTitle, CardFooter } from "@/components/ui/card";
import { Input } from "@/components/ui/input";
import {
  Table,
  TableBody,
  TableCell,
  TableHead,
  TableHeader,
  TableRow,
} from "@/components/ui/table";
import { SortableTableHead } from "@/components/ui/sortable-table-head";
import { Button } from "@/components/ui/button";
import { PlusCircle, Pencil, Download, Upload } from "lucide-react";
import { formatCurrency } from "@/lib/utils";
import dynamic from "next/dynamic";

const ItemDialog = dynamic(
  () => import("./item-dialog").then((m) => m.ItemDialog),
  { ssr: false }
);
import { useIsMobile } from "@/hooks/use-mobile";
import { compareNumber, compareText, useSortableData } from "@/hooks/use-sortable-data";
import { useApi } from "@/lib/api";
import { useToast } from "@/hooks/use-toast";
import { useDebounce } from "@/hooks/use-debounce";
import { parseItemsCsv, serializeItemsToCsv } from "@/lib/item-csv";
import { triggerCsvDownload } from "@/lib/csv-utils";

type ItemsClientProps = {
  items: Item[];
};

type ItemSortKey = "name" | "group" | "price" | "purchasePrice";

export function ItemsClient({ items: initialItems }: ItemsClientProps) {
  const router = useRouter();
  const { getItems, importItems } = useApi();
  const { toast } = useToast();
  const fileInputRef = useRef<HTMLInputElement>(null);

  const [isDialogOpen, setIsDialogOpen] = useState(false);
  const [selectedItem, setSelectedItem] = useState<Item | null>(null);
  const [items, setItems] = useState(initialItems);
  const [isImporting, setIsImporting] = useState(false);
  
  const [itemSearch, setItemSearch] = useState("");
  const [groupSearch, setGroupSearch] = useState("");
  const debouncedItemSearch = useDebounce(itemSearch, 200);
  const debouncedGroupSearch = useDebounce(groupSearch, 200);

  const filteredItems = useMemo(() => {
    return items.filter(item => {
      const matchesItem = item.name.toLowerCase().includes(debouncedItemSearch.toLowerCase());
      const matchesGroup = (item.group_name || "").toLowerCase().includes(debouncedGroupSearch.toLowerCase());
      return matchesItem && matchesGroup;
    });
  }, [items, debouncedItemSearch, debouncedGroupSearch]);

  const isMobile = useIsMobile();
  const { sortedData: sortedItems, sortConfig, requestSort } = useSortableData<Item, ItemSortKey>(
    filteredItems,
    {
      name: (first, second) => compareText(first.name, second.name),
      group: (first, second) => compareText(first.group_name, second.group_name),
      price: (first, second) => compareNumber(first.price, second.price),
      purchasePrice: (first, second) => compareNumber(first.purchasePrice ?? 0, second.purchasePrice ?? 0),
    }
  );

  const sortableHeadProps = (key: ItemSortKey) => ({
    active: sortConfig?.key === key,
    direction: sortConfig?.key === key ? sortConfig.direction : undefined,
    onSort: () => requestSort(key),
  });

  useEffect(() => {
    setItems(initialItems);
  }, [initialItems]);

  const handleEdit = (item: Item) => {
    setSelectedItem(item);
    setIsDialogOpen(true);
  };

  const handleAdd = () => {
    setSelectedItem(null);
    setIsDialogOpen(true);
  };

  const handleDialogClose = (open: boolean) => {
    if (!open) {
      setSelectedItem(null);
    }
    setIsDialogOpen(open);
  };

  const handleExportCsv = async () => {
    try {
      const latestItems = await getItems();
      const csvText = serializeItemsToCsv(latestItems);
      const today = new Date().toISOString().slice(0, 10);
      triggerCsvDownload(`items_export_${today}.csv`, csvText);

      toast({
        title: "CSV Exported",
        description: `Exported ${latestItems.length} item(s).`,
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
      const { items: parsedItems, errors } = parseItemsCsv(text);

      if (parsedItems.length === 0) {
        toast({
          variant: "destructive",
          title: "Import Failed",
          description: errors[0] || "No valid items found in CSV.",
        });
        return;
      }

      const result = await importItems(parsedItems);
      const freshItems = await getItems();
      setItems(freshItems);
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

  const itemsContent = sortedItems.length === 0 ? (
    <div className="text-center text-muted-foreground mt-8">
      No items found.
    </div>
  ) : (
    isMobile ? (
      <div className="space-y-4">
        {sortedItems.map((item) => (
          <Card key={item.id}>
            <CardHeader>
              <CardTitle>{item.name}</CardTitle>
            </CardHeader>
            <CardContent className="space-y-2">
              <div className="flex justify-between text-sm">
                <span className="text-muted-foreground">Group</span>
                <span>{item.group_name || 'N/A'}</span>
              </div>
              <div className="flex justify-between text-sm">
                <span className="text-muted-foreground">Purchase Price</span>
                <span>{formatCurrency(item.purchasePrice ?? 0)}</span>
              </div>
              <div className="flex justify-between font-semibold">
                <span className="text-foreground">Sale Price</span>
                <span>{formatCurrency(item.price)}</span>
              </div>
            </CardContent>
            <CardFooter className="flex justify-end">
              <Button variant="ghost" size="icon" onClick={() => handleEdit(item)}>
                <Pencil className="h-4 w-4" />
                <span className="sr-only">Edit</span>
              </Button>
            </CardFooter>
          </Card>
        ))}
      </div>
    ) : (
      <Card>
        <CardContent className="p-0">
          <Table>
            <TableHeader>
              <TableRow>
                <SortableTableHead {...sortableHeadProps("name")}>Item Name</SortableTableHead>
                <SortableTableHead {...sortableHeadProps("group")}>Group</SortableTableHead>
                <SortableTableHead {...sortableHeadProps("purchasePrice")} className="text-right" align="right">Purchase Price</SortableTableHead>
                <SortableTableHead {...sortableHeadProps("price")} className="text-right" align="right">Sale Price</SortableTableHead>
                <TableHead className="w-20 text-right">Actions</TableHead>
              </TableRow>
            </TableHeader>
            <TableBody>
              {sortedItems.map((item) => (
                <TableRow key={item.id}>
                  <TableCell className="font-medium">{item.name}</TableCell>
                  <TableCell>{item.group_name}</TableCell>
                  <TableCell className="text-right">
                    {formatCurrency(item.purchasePrice ?? 0)}
                  </TableCell>
                  <TableCell className="text-right">
                    {formatCurrency(item.price)}
                  </TableCell>
                  <TableCell className="text-right">
                    <Button variant="ghost" size="icon" onClick={() => handleEdit(item)}>
                      <Pencil className="h-4 w-4" />
                      <span className="sr-only">Edit</span>
                    </Button>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </CardContent>
      </Card>
    )
  );

  return (
    <div className="space-y-4">
      <input
        ref={fileInputRef}
        type="file"
        accept=".csv,text/csv"
        className="hidden"
        onChange={handleFileChange}
      />
      <div className="flex flex-col sm:flex-row justify-between items-start sm:items-center gap-4">
        <div className="flex flex-col sm:flex-row gap-4 w-full sm:w-auto flex-1">
          <Input 
            placeholder="Search by item name..." 
            value={itemSearch}
            onChange={(e) => setItemSearch(e.target.value)}
            className="max-w-xs"
          />
          <Input 
            placeholder="Search by group..." 
            value={groupSearch}
            onChange={(e) => setGroupSearch(e.target.value)}
            className="max-w-xs"
          />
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
          <Button onClick={handleAdd}>
            <PlusCircle className="mr-2 h-4 w-4" />
            Add New Item
          </Button>
        </div>
      </div>
      {itemsContent}
      {isDialogOpen && (
      <ItemDialog 
        key={selectedItem?.id}
        open={isDialogOpen} 
        onOpenChange={handleDialogClose} 
        item={selectedItem} 
      />
      )}
    </div>
  );
}
