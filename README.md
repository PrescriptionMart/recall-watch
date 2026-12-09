# Recall Lookup

An internal Prescription Mart tool for patient calls. It is a searchable, phone-friendly version of FDA's drug recall Enforcement Report: type a drug, brand, NDC, company or recall number, add the lot number from the patient's bottle, and see whether that lot is part of a recall.

**Live page:** https://prescriptionmart.github.io/recall-watch/

## How it works

- Data is FDA's drug recall Enforcement Report data (openFDA, public government data): every drug recall FDA has posted since 2019. A scheduled job copies it into `recalls.json` whenever FDA publishes an update (weekly), so searches run instantly in the browser and never hit FDA's request limits.
- The same job collects news coverage of FDA drug recalls into `alerts.json`, because news often comes before FDA posts the official recall. Matching stories show above the FDA results.
- If the saved copy cannot load, the page searches FDA directly instead.
- A daily health check runs the live page against FDA and opens an issue in this repository if anything is wrong.
- No patient information of any kind is entered, stored, or transmitted by this page.

## How to use it

1. Type a drug name (brand or generic), NDC, company or recall number in the first box.
2. If the patient has the bottle, type the lot number in the second box. Each recall then says whether that lot is listed. A lot number on its own works too.
3. Filters narrow to ongoing recalls, a recall class, or the last 12 months.
4. The search is kept in the address bar, so a link to it can be shared.

## Notes

This page is for looking up recall facts. Confirm details on the FDA record before acting, and route clinical questions to a pharmacist.
