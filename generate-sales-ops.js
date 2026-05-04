#!/usr/bin/env node
/**
 * Sales Strategy & Ops Dashboard Generator
 *
 * Reads data/sales-ops-data.json and template.html, injects SALES_OPS_DATA,
 * writes output/Sales_Strategy_Ops.html.
 *
 * Usage:
 *   node sales-ops-dashboard/generate-sales-ops.js
 */

const fs = require('fs');
const path = require('path');

const ROOT = __dirname;
const DATA_PATH = path.join(ROOT, 'data', 'sales-ops-data.json');
const TEMPLATE_PATH = path.join(ROOT, 'template.html');
const OUTPUT_PATH = path.join(ROOT, 'output', 'Sales_Strategy_Ops.html');

function main() {
  console.log('[generate-sales-ops] Starting...');

  // 1. Read data JSON
  if (!fs.existsSync(DATA_PATH)) {
    console.error(`ERROR: ${DATA_PATH} not found. Run fetch first.`);
    process.exit(1);
  }
  const data = JSON.parse(fs.readFileSync(DATA_PATH, 'utf8'));
  console.log(`  Generated at: ${data.generated_at}`);
  console.log(`  Gong calls: ${data.summary?.total_calls || 0}`);
  console.log(`  Companies: ${data.summary?.unique_companies || 0}`);
  console.log(`  Matched customers: ${data.summary?.matched_customers || 0}`);
  console.log(`  Sellers: ${(data.sellers || []).length}`);
  console.log(`  Deals: ${(data.deals || []).length}`);
  console.log(`  Renewal risk: ${(data.strategic_signals?.renewal_risk || []).length}`);
  console.log(`  Upsell candidates: ${(data.strategic_signals?.upsell_candidates || []).length}`);

  // 2. Read template HTML
  if (!fs.existsSync(TEMPLATE_PATH)) {
    console.error(`ERROR: ${TEMPLATE_PATH} not found.`);
    process.exit(1);
  }
  let html = fs.readFileSync(TEMPLATE_PATH, 'utf8');

  // 3. Inject data — escape </script> to prevent XSS
  const dataJson = JSON.stringify(data, null, 2).replace(/<\/script>/gi, '<\\/script>');
  html = html.replace(
    'const SALES_OPS_DATA = {};',
    `const SALES_OPS_DATA = ${dataJson};`
  );

  // 4. Write output
  const outputDir = path.dirname(OUTPUT_PATH);
  if (!fs.existsSync(outputDir)) {
    fs.mkdirSync(outputDir, { recursive: true });
  }
  fs.writeFileSync(OUTPUT_PATH, html, 'utf8');

  const sizeMb = (Buffer.byteLength(html) / (1024 * 1024)).toFixed(2);
  console.log(`  Output: ${OUTPUT_PATH} (${sizeMb} MB)`);
  console.log('  Done.');
}

main();
