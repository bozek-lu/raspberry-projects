// The year's numbers from Actual for the year in review (~/year_review.py). stats.sh runs it after stats.mjs in
// December (the year so far) and January (the whole past year). Private: only year_review.py reads it.
import { renameSync, writeFileSync } from "node:fs";
import * as api from "@actual-app/api";

const { ACTUAL_PASSWORD, ACTUAL_SYNC_ID } = process.env;
const OUT = "/app/year.json";
const ACCOUNT = process.env.ACTUAL_ACCOUNT || "Personal";
const OWN_TRANSFERS = "Between my accounts";
// Moving money or paying people is not shopping: left out of the shops and the biggest purchases
const NOT_SHOPS = new Set([OWN_TRANSFERS, "Family & friends", "Revolut", "Bank fees", "Cash withdrawals", "Taxes", "Accountant", "Housing fees", "Energy, internet & phone", "Subscriptions"]);

const now = new Date();
const ymd = d => d.toLocaleDateString("sv-SE");
const year = now.getMonth() === 0 ? now.getFullYear() - 1 : now.getFullYear();
const end = [`${year}-12-31`, ymd(now)].sort()[0];

await api.init({ dataDir: "/app/cache", serverURL: "http://127.0.0.1:5006", password: ACTUAL_PASSWORD });
await api.downloadBudget(ACTUAL_SYNC_ID);
const categories = Object.fromEntries((await api.getCategories()).map(c => [c.id, c.name]));
const payees = Object.fromEntries((await api.getPayees()).map(p => [p.id, p.name]));
const account = (await api.getAccounts()).find(a => a.name === ACCOUNT);
const tx = (await api.getTransactions(account.id, `${year}-01-01`, end))
	.filter(t => !t.is_parent && !t.starting_balance_flag)
	.map(t => ({ date: t.date, zl: -t.amount / 100, cat: categories[t.category] ?? "Uncategorized", payee: payees[t.payee] ?? t.imported_payee ?? "?" }));
await api.shutdown();

const out = tx.filter(t => t.zl > 0 && t.cat !== OWN_TRANSFERS);
const sum = list => Math.round(list.reduce((s, t) => s + t.zl, 0));
const group = (list, key) => {
	const by = {};
	for (const t of list) (by[key(t)] ??= []).push(t);
	return Object.entries(by).map(([name, l]) => ({ name, zl: sum(l), count: l.length }));
};
const shops = out.filter(t => !NOT_SHOPS.has(t.cat));

// Days without any spending, and the longest run of them
const spendDays = new Set(out.map(t => t.date));
let free = 0, run = 0, longest = 0;
for (const d = new Date(year, 0, 1, 12); ymd(d) <= end; d.setDate(d.getDate() + 1)) {
	run = spendDays.has(ymd(d)) ? 0 : run + 1;
	if (run) free++;
	longest = Math.max(longest, run);
}

const data = {
	year,
	to: end,
	complete: end === `${year}-12-31` && ymd(now) > end,
	spent: sum(out),
	payments: out.length,
	months: Array.from({ length: 12 }, (_, m) => sum(out.filter(t => Number(t.date.slice(5, 7)) === m + 1))),
	categories: group(out, t => t.cat).sort((a, b) => b.zl - a.zl),
	shops: group(shops, t => t.payee).sort((a, b) => b.count - a.count || b.zl - a.zl).slice(0, 5),
	biggest: [...shops].sort((a, b) => b.zl - a.zl).slice(0, 3).map(t => ({ name: t.payee, zl: Math.round(t.zl), date: t.date, category: t.cat })),
	free_days: free,
	longest_free_run: longest,
};
writeFileSync(OUT + ".tmp", JSON.stringify(data));
renameSync(OUT + ".tmp", OUT);
console.log(new Date().toISOString(), "year written");
