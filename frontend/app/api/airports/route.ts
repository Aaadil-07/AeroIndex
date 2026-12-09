import { readFile } from "node:fs/promises";
import path from "node:path";
import { NextResponse } from "next/server";

export const dynamic = "force-dynamic";

function parseCsv(text: string) {
  const rows: string[][] = [];
  let row: string[] = [];
  let field = "";
  let quoted = false;
  const source = text.replace(/^\uFEFF/, "");

  for (let index = 0; index < source.length; index += 1) {
    const character = source[index];

    if (character === '"') {
      if (quoted && source[index + 1] === '"') {
        field += '"';
        index += 1;
      } else {
        quoted = !quoted;
      }
    } else if (character === "," && !quoted) {
      row.push(field);
      field = "";
    } else if ((character === "\n" || character === "\r") && !quoted) {
      if (character === "\r" && source[index + 1] === "\n") index += 1;
      row.push(field);
      if (row.some((value) => value.trim())) rows.push(row);
      row = [];
      field = "";
    } else {
      field += character;
    }
  }

  if (field || row.length) {
    row.push(field);
    rows.push(row);
  }

  return rows;
}

export async function GET() {
  const csvPath = path.resolve(
    process.cwd(),
    "..",
    "data",
    "india-airport-codes.csv"
  );
  const csv = await readFile(csvPath, "utf8");
  const [header, ...records] = parseCsv(csv);
  const columns = new Map(header.map((name, index) => [name, index]));
  const iataIndex = columns.get("iata");
  const nameIndex = columns.get("name");
  const cityIndex = columns.get("city");
  const serviceIndex = columns.get("scheduled_service");

  if (
    iataIndex === undefined ||
    nameIndex === undefined ||
    cityIndex === undefined ||
    serviceIndex === undefined
  ) {
    throw new Error("Airport dataset is missing required columns.");
  }

  const airports = records
    .filter(
      (record) =>
        record[serviceIndex]?.trim().toLocaleLowerCase() === "yes" &&
        /^[A-Z]{3}$/.test(record[iataIndex]?.trim().toLocaleUpperCase() ?? "")
    )
    .map((record) => ({
      iata: record[iataIndex].trim().toLocaleUpperCase(),
      name: record[nameIndex].trim(),
      city: record[cityIndex].trim(),
    }));

  return NextResponse.json(airports, {
    headers: { "Cache-Control": "public, max-age=3600" },
  });
}
