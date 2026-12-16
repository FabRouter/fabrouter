---
name: fabrouter-quote-pack
description: >-
  Take a set of parts from a plan to a request for quotes with FabRouter: run plan_project on
  every part, fix what blocks the order, then build a quote pack with request_quotes (STEP files,
  PDF drawings, an RFQ sheet and a drafted message per maker) and present the makers. Use it
  when someone wants real prices, wants to order parts, or asks who can make a set of parts.
  FabRouter never sends anything; the person sends the messages.
license: Apache-2.0
metadata:
  author: VBOT Technologies
  version: "0.3.15"
---

# From parts to a quote pack

## Steps

1. **Collect the facts.** Every part (template + parameters, a STEP file, or local code),
   quantity per part, the delivery country and city, and when they are needed. Ask only for
   what is missing.
2. **Plan.** Call `plan_project` once with all parts, `country` and `city`. It builds, checks,
   picks a process, prices each part and the order, and lists what `blocking` the order and
   which makers can make everything.
3. **Fix blockers.** For each entry in `blocking`, apply its `fix` (change parameters, the STEP,
   or the code) and run `plan_project` again. Do not continue while anything blocks.
4. **Quote pack.** Call `request_quotes` with the same parts, `country`, `city`, the `deadline`
   in the person's words, any `note` (finish, packing, certificates) and `max_makers` (1 to 15,
   default 5). It returns a zip of STEPs, drawings and an RFQ sheet, plus a ready-to-paste
   message for each maker.
5. **Present it.** Give the person:
   - the order estimate, labelled as an estimate, not a quote;
   - the makers listed, with how to reach each one;
   - the quote-pack download link (it expires within about a day: save it);
   - the drafted messages, ready to copy.
6. **Stop there.** Say plainly that nothing has been sent. The person contacts the makers.

## Rules

- Never claim a maker has agreed to anything or quoted a price.
- If no maker covers every part, say which parts each maker covers, or suggest `find_makers`
  per process.
- Warnings that remain (tight clearances, extra setups) go in the summary so the person can
  raise them with the maker.
