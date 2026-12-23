import type { CsvImportCustomerPayload } from "./actions";
import type { Customer } from "./types";
import {
  escapeCsvCell,
  findColumnIndex,
  normalizeHeader,
  parseCsvMatrix,
} from "./csv-utils";

const CSV_HEADERS = ["name", "phone"] as const;

/**
 * Serializes customers into a UTF-8 RFC 4180 CSV string.
 */
export function serializeCustomersToCsv(customers: Customer[]): string {
  const lines: string[] = [CSV_HEADERS.join(",")];

  for (const customer of customers) {
    const row = [
      escapeCsvCell((customer.name ?? "").trim()),
      escapeCsvCell((customer.phone ?? "").trim()),
    ];
    lines.push(row.join(","));
  }

  return `\uFEFF${lines.join("\r\n")}\r\n`;
}

export type ParsedCsvCustomersResult = {
  customers: CsvImportCustomerPayload[];
  errors: string[];
};

/**
 * Parses a CSV file containing customer `name` and `phone` columns into import payloads.
 */
export function parseCustomersCsv(rawText: string): ParsedCsvCustomersResult {
  const matrix = parseCsvMatrix(rawText);
  if (matrix.length < 2) {
    return {
      customers: [],
      errors: ["CSV must contain a header row and at least one customer row."],
    };
  }

  const normalizedHeaders = matrix[0].map(normalizeHeader);
  const nameIdx = findColumnIndex(normalizedHeaders, [
    "name",
    "customer_name",
    "customer",
    "full_name",
  ]);
  const phoneIdx = findColumnIndex(normalizedHeaders, [
    "phone",
    "phone_number",
    "phonenumber",
    "mobile",
    "mobile_number",
    "contact",
  ]);

  if (nameIdx === -1 || phoneIdx === -1) {
    return {
      customers: [],
      errors: ['CSV header must include both "name" and "phone" columns.'],
    };
  }

  const customers: CsvImportCustomerPayload[] = [];
  const errors: string[] = [];

  for (let rowIndex = 1; rowIndex < matrix.length; rowIndex += 1) {
    const row = matrix[rowIndex];
    const lineNum = rowIndex + 1;

    const name = (row[nameIdx] ?? "").trim();
    if (!name) {
      errors.push(`Row ${lineNum}: Missing customer name.`);
      continue;
    }

    const phone = (row[phoneIdx] ?? "").trim();
    if (!phone) {
      errors.push(`Row ${lineNum} (${name}): Missing phone number.`);
      continue;
    }
    if (phone.length > 50) {
      errors.push(`Row ${lineNum} (${name}): Phone exceeds 50 characters.`);
      continue;
    }

    customers.push({ name, phone });
  }

  return { customers, errors };
}
