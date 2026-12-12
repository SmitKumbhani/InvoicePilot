import type { CsvImportItemPayload } from "./actions";
import type { Item } from "./types";

const CSV_HEADERS = ["name", "group_name", "selling_price", "purchase_price"] as const;

function escapeCsvCell(value: string): string {
  if (/[",\r\n]/.test(value)) {
    return `"${value.replace(/"/g, '""')}"`;
  }
  return value;
}

/**
 * Serializes items into a UTF-8 RFC 4180 CSV string compatible with the Flutter Android app.
 */
export function serializeItemsToCsv(items: Item[]): string {
  const lines: string[] = [CSV_HEADERS.join(",")];

  for (const item of items) {
    const row = [
      escapeCsvCell((item.name ?? "").trim()),
      escapeCsvCell((item.group_name ?? "").trim()),
      Number(item.price ?? 0).toFixed(2),
      Number(item.purchasePrice ?? 0).toFixed(2),
    ];
    lines.push(row.join(","));
  }

  return `\uFEFF${lines.join("\r\n")}\r\n`;
}

function parseCsvMatrix(rawText: string): string[][] {
  const text = rawText.replace(/^\uFEFF/, "");
  const rows: string[][] = [];
  let currentRow: string[] = [];
  let currentCell = "";
  let inQuotes = false;

  for (let i = 0; i < text.length; i += 1) {
    const ch = text[i];

    if (inQuotes) {
      if (ch === '"') {
        if (i + 1 < text.length && text[i + 1] === '"') {
          currentCell += '"';
          i += 1;
        } else {
          inQuotes = false;
        }
      } else {
        currentCell += ch;
      }
      continue;
    }

    if (ch === '"') {
      inQuotes = true;
    } else if (ch === ",") {
      currentRow.push(currentCell);
      currentCell = "";
    } else if (ch === "\r") {
      currentRow.push(currentCell);
      rows.push(currentRow);
      currentRow = [];
      currentCell = "";
      if (i + 1 < text.length && text[i + 1] === "\n") {
        i += 1;
      }
    } else if (ch === "\n") {
      currentRow.push(currentCell);
      rows.push(currentRow);
      currentRow = [];
      currentCell = "";
    } else {
      currentCell += ch;
    }
  }

  if (currentCell.length > 0 || currentRow.length > 0) {
    currentRow.push(currentCell);
    rows.push(currentRow);
  }

  return rows.filter((row) => row.some((cell) => cell.trim().length > 0));
}

function normalizeHeader(header: string): string {
  return header.trim().toLowerCase().replace(/[\s-]+/g, "_");
}

function findColumnIndex(headers: string[], aliases: string[]): number {
  for (const alias of aliases) {
    const idx = headers.indexOf(alias);
    if (idx !== -1) return idx;
  }
  return -1;
}

function parseNonNegativePrice(raw: string): number | null {
  const cleaned = raw.trim().replace(/^[₹$]\s*/, "");
  if (!cleaned) return null;
  const parsed = Number(cleaned);
  if (!Number.isFinite(parsed) || parsed < 0) {
    return Number.NaN;
  }
  return Math.round(parsed * 100) / 100;
}

export type ParsedCsvItemsResult = {
  items: CsvImportItemPayload[];
  errors: string[];
};

/**
 * Parses a CSV file matching `name,group_name,selling_price,purchase_price` into import payloads.
 */
export function parseItemsCsv(rawText: string): ParsedCsvItemsResult {
  const matrix = parseCsvMatrix(rawText);
  if (matrix.length < 2) {
    return {
      items: [],
      errors: ["CSV must contain a header row and at least one item row."],
    };
  }

  const normalizedHeaders = matrix[0].map(normalizeHeader);
  const nameIdx = findColumnIndex(normalizedHeaders, ["name", "item_name", "item"]);
  const groupIdx = findColumnIndex(normalizedHeaders, ["group_name", "groupname", "group"]);
  const sellingIdx = findColumnIndex(normalizedHeaders, [
    "selling_price",
    "sellingprice",
    "sale_price",
    "saleprice",
    "price",
  ]);
  const purchaseIdx = findColumnIndex(normalizedHeaders, [
    "purchase_price",
    "purchaseprice",
    "buy_price",
    "buyprice",
    "cost_price",
  ]);

  if (nameIdx === -1 || sellingIdx === -1) {
    return {
      items: [],
      errors: [
        'CSV header must include at least "name" and "selling_price" (or "price").',
      ],
    };
  }

  const items: CsvImportItemPayload[] = [];
  const errors: string[] = [];

  for (let rowIndex = 1; rowIndex < matrix.length; rowIndex += 1) {
    const row = matrix[rowIndex];
    const lineNum = rowIndex + 1;

    const name = (row[nameIdx] ?? "").trim();
    if (!name) {
      errors.push(`Row ${lineNum}: Missing item name.`);
      continue;
    }

    const groupName = groupIdx !== -1 ? (row[groupIdx] ?? "").trim() : "";

    const rawSelling = row[sellingIdx] ?? "";
    const sellingPrice = parseNonNegativePrice(rawSelling);
    if (sellingPrice === null || Number.isNaN(sellingPrice)) {
      errors.push(`Row ${lineNum} (${name}): Invalid or missing selling_price "${rawSelling}".`);
      continue;
    }

    let purchasePrice: number | undefined;
    if (purchaseIdx !== -1) {
      const rawPurchase = row[purchaseIdx] ?? "";
      if (rawPurchase.trim() !== "") {
        const parsedPurchase = parseNonNegativePrice(rawPurchase);
        if (parsedPurchase === null || Number.isNaN(parsedPurchase)) {
          errors.push(`Row ${lineNum} (${name}): Invalid purchase_price "${rawPurchase}".`);
          continue;
        }
        purchasePrice = parsedPurchase;
      }
    }

    items.push({
      name,
      group_name: groupName,
      selling_price: sellingPrice,
      ...(purchasePrice !== undefined ? { purchase_price: purchasePrice } : {}),
    });
  }

  return { items, errors };
}
