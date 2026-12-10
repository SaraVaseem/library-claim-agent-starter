# Ground truth and results

Final run: sweep `mxgzsbdobig9ko-1`, 2026-12-10, 316.5 s, 1,013 frames, United States / USD. The packet
was written 1,059 s (17.65 min) after the sweep ended and is valid against the contract. Why most
results are empty is explained in `FAILURE_LOG.md` (speed choices and two stage crashes).

## Where the ground truth comes from

| File | Rows | Source |
|---|---|---|
| `ground_truth/spine_titles.csv` | 100 books | the policyholder's own list of the books on the shelves |
| `ground_truth/measured_books.csv` | 20 books (17 with a height) | published dimensions of the common US edition, from retailer and publisher listings (Target, eBay, bookshop.org, bookstores.com, publisher pages, a library catalogue), with the edition/ISBN and the source link on each row. Listing sizes, not tape-measured: an edition that differs from the copy on the shelf can differ in size |
| `ground_truth/checked_prices.csv` | 15 books | US prices in USD checked on 2026-12-09 on Target, Walmart, Barnes & Noble, eBay, ThriftBooks and Half Price Books; new and used each with its source link. Not Amazon, which the pipeline itself prices from, so the check is independent |
| `ground_truth/room.csv` | room | length 3.2 m × width 3.048 m, ceiling 2.743 m: floor 9.75 m². Wall area (gross 34.28 m² minus doors and windows) still to be measured |
| `ground_truth/items.csv` | non-book items | to be filled in; it must list the bookcases too |

## Results against the pass bars

| Bar | Target | Truth | System | Result |
|---|---|---|---|---|
| Book count | within 5% | 100 | 71 | −29%: fail |
| Titles identified | ≥ 70% | 100 books | 0 identified (71 unidentified lines) | 0%: fail |
| Titles confidently wrong | ≤ 3% | | 0 | 0%: pass |
| Spine dimensions | within 15% on 20 | 17 with a listed height | none | 0 of 17: fail |
| Book prices | within 25% on 15 | 15 checked | none | 0 of 15: fail |
| Non-book items | ≥ 80%, right category | items.csv | 0 (stage failed) | fail |
| Floor area | within 10% | 9.75 m² | not measured | fail |
| Wall area | within 15% | to be measured | not measured | fail |
| Time to packet | < 5 min | | 17.65 min | fail |
| Output contract | valid packet | | valid, every line with a saved frame | pass |

Second-country test (10 books in Canada / CAD): not run, because no book was identified to price.

## Spine dimensions: truth next to the system

| Title | Edition | Height cm (truth / system) | Thickness cm (truth / system) |
|---|---|---|---|
| Atomic Habits | HC 9780735211292 | 23.6 / — | 2.8 / — |
| The Power of Habit | PB 9780812981605 | 20.3 / — | 2.3 / — |
| The Psychology of Money | PB 9780857197689 | 21.3 / — | 2.3 / — |
| 12 Rules for Life: An Antidote to Chaos | HC 9780345816023 | 23.6 / — | 3.6 / — |
| Beyond Order: 12 More Rules for Life | HC 9780593084649 | 23.6 / — | 3.6 / — |
| Born a Crime | PB 9780399588198 | 20.8 / — | 1.8 / — |
| Four Thousand Weeks | HC 9780374159122 | 20.8 / — | 2.5 / — |
| Untangled | PB 9780553393071 | 19.8 / — | 2.3 / — |
| Why Has Nobody Told Me This Before? | PB 9780063227941 | 20.3 / — | 1.5 / — |
| I Am Malala | PB 9780316322423 | 21.0 / — | 2.5 / — |
| Feeling Good | PB 9780380731763 | 20.3 / — | 3.0 / — |
| THE CLEAR QURAN | 9781952115066 | 22.2 / — | 4.4 / — |
| International Dictionary of English | Cambridge International Dictionary of English 1995 | 23.4 / — | 5.6 / — |
| Ways of the World: A Global History with Sources | not found | — / — | — / — |
| Professional C# | 1st ed. 9781861004994 | 22.9 / — | 6.4 / — |
| Dynamic HTML: The Definitive Reference | 1st ed. 1565924940 | 23.4 / — | — / — |
| I Can Help Washing | not found | — / — | — / — |
| Jack and the Beanstalk | not found | — / — | — / — |
| Secrets of Divine Love | PB 9781734231205 | 22.9 / — | 2.2 / — |
| Set Boundaries, Find Peace | HC 9780593192092 | 20.6 / — | 3.0 / — |

## Book prices: truth next to the system (USD)

| Title | New (truth / system) | Used (truth / system) | Source |
|---|---|---|---|
| Atomic Habits | 15.39 / — | — / — | https://www.target.com/p/-/A-53921029 |
| The Power of Habit | 8.90 / — | 5.45 / — | https://www.ebay.com/itm/186850545016 |
| The Psychology of Money | 10.99 / — | — / — | https://www.target.com/p/-/A-87838472 |
| 12 Rules for Life: An Antidote to Chaos | 24.95 / — | 8.22 / — | https://www.barnesandnoble.com/w/1126270657 |
| Beyond Order: 12 More Rules for Life | 15.60 / — | — / — | https://www.target.com/p/-/A-81968628 |
| Born a Crime | 10.09 / — | 5.87 / — | https://www.target.com/p/-/A-54351152 |
| Four Thousand Weeks | 15.49 / — | — / — | https://www.target.com/p/-/A-84771844 |
| Untangled | 11.00 / — | 4.79 / — | https://www.target.com/p/-/A-52197437 |
| Why Has Nobody Told Me This Before? | 15.99 / — | — / — | Target listing via Shipt |
| I Am Malala | — / — | 5.99 / — | https://www.ebay.com/p/1136706248 |
| Feeling Good | 18.12 / — | — / — | https://www.bookstores.com/books/feeling-good-david-d-burns/9780380731763 |
| Set Boundaries, Find Peace | 14.24 / — | 9.97 / — | https://www.target.com/p/-/A-81822622 |
| Secrets of Divine Love | 15.98 / — | 12.49 / — | https://www.target.com/p/-/A-89805784 |
| Hold On to Your Kids | 11.99 / — | 6.73 / — | https://www.target.com/p/-/A-11459334 |
| THE CLEAR QURAN | 25.90 / — | — / — | https://www.walmart.com/ip/2201153475 |

## What the system did produce

- 71 book lines on seven shelves (S01–S07), each with its best frame, box and number of sightings.
  34 of them were only ever seen cut off by the frame edge; 24 were seen in three frames or fewer.
- Every book line carries its reasons for review (spine unreadable, no dimensions, not identified).
- Four pipeline lines in the review queue: `read_spines` failed, `price_books` failed,
  `build_items` failed (Gemini 503), `build_room` timed out.

Re-run after the fixes with `python scripts/run_pipeline.py mxgzsbdobig9ko --sweep 1 --from read_spines --validate`;
`validate_sweep.py` then regenerates this comparison automatically, line by line.
