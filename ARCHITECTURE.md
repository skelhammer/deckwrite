# Architecture

How Deckwrite is put together, the decisions behind it, and the rules later phases must follow. The [README](README.md) covers setup; this file covers design.

## Goals

A personal Commander deck builder for casual play that:

1. Holds a whole collection and every deck, with quantities and condition, for paper and for MTG Arena.
2. Checks every deck for legality (Commander first; Standard for deck checks only).
3. Suggests synergy upgrades within a budget, preferring cards already owned, then cheap cards printed after the collection's newest card.
4. Shows which spare cards are worth selling, at online and cash prices.

Out of scope: hosting on a public server, competitive play. Paid services are optional extras only; everything else works for $0.

## Decisions

| Area | Decision |
| --- | --- |
| Where it runs | A local web app on the owner's computer, opened in a browser. `manage.py serve` (waitress + WhiteNoise) makes it reachable from a phone on the same home network; the computer's own addresses are allowed automatically, so no address is ever written into the repo. It also answers on `::1`, which browsers try first for `localhost`. |
| Stack | Python 3.15, Django 6.1, PostgreSQL 18. Plain Django templates and one responsive stylesheet; no front-end framework. |
| Cost | $0 to run. Only free data downloads; the deck tools are rule-based. The optional AI helper uses either the Claude Code tool on your Claude plan (no extra cost) or the Anthropic API (billed per question), whichever is set up. |
| Card data refresh | Manual: a **Sync card data** button (or `manage.py sync_cards`), pressed after a set release or before pricing decisions. |
| Offline | Everything works offline except sync, first-time image loads, what other players run from EDHREC (looked up when a deck without a saved copy is opened, and for its popular cards and upgrade plan; cached a week; only the commander's name and the themes picked for the deck are sent), and Ask AI. |
| Users | Login required on every page from day one. Collection and deck rows carry an `owner`, so a second player can get an account without a schema change. |
| Formats | Rules live in `FormatProfile` rows, so Standard is a profile, not a rewrite. |
| Hard-coding | Never hard-code legality, ban lists, or the Game Changer list: read them from synced data. Bracket limits are settings, not code. |
| Screens | Laptop first; card lookup, deck view and import are designed for phone from the start. |
| Versions | Track the newest releases of Python, Django, PostgreSQL and dependencies. |

## Layout

```
config/       settings (all secrets and machine-specific values from .env), root URLs
accounts/     custom User model
cards/        card knowledge: models, Scryfall client, sync, search, card pages, image cache, `serve` command
collection/   ownership and decks: models, importing.py (CSV import), decklist.py (paste),
              ownership.py (warnings), collection and deck views
templates/    base layout and pages
static/css/   app.css (light and dark, phone breakpoints)
data/         (gitignored) downloaded bulk files and cached images
```

## Data sources

| Source | Provides | How it is used |
| --- | --- | --- |
| [Scryfall bulk data](https://scryfall.com/docs/api/bulk-data) | Oracle Cards (one per card), Default Cards (every printing), Oracle Tags (Tagger tags with hierarchy) | Downloaded on sync as gzipped JSON Lines and upserted into Postgres. Supplies text, types, mana value, color identity, legalities, the `game_changer` flag, rarity, images and daily retail prices. |
| [TCGCSV](https://tcgcsv.com/) | TCGplayer's low, mid and market prices | A free daily copy of TCGplayer's price lists, one file per set, matched by the product numbers Scryfall gives. Loaded into `TcgPrice` at most once a day, with a pause between requests (`cards/tcgplayer.py`). |
| [Card Kingdom](https://api.cardkingdom.com/api/v2/pricelist) and [Mana Pool](https://manapool.com/api/v1/prices/singles) | Near mint prices per printing and finish, and Card Kingdom's buying prices | Public price lists keyed by Scryfall id, loaded into `StorePrice` at each sync (`cards/stores.py`, or `manage.py sync_stores`). Shown on card pages and wish list totals only; everything else uses the TCGplayer price. A store that fails keeps its old prices. |
| [Commander Spellbook](https://commanderspellbook.com/) | Every known combo | Bulk file, downloaded on sync at most weekly and matched locally. |

Rules for these sources:

- Send a User-Agent naming the app and its repository (never a personal email) and an Accept header. Stay under Scryfall's [rate limits](https://scryfall.com/docs/api/rate-limits); the bulk files make per-card API calls unnecessary.
- Scryfall prices are about a day old. Show the sync date next to prices.
- Scryfall's terms require adding value rather than republishing their data. A personal collection and deck analyzer does; the repository never contains Scryfall data.

## Sync

```mermaid
flowchart LR
    idx[Scryfall bulk-data index] -->|updated_at unchanged| skip[Already up to date]
    idx -->|changed or --force| dl[Download 3 files to data/scryfall]
    dl --> oc[Oracle Cards -> Card upsert]
    oc --> dc[Default Cards -> Printing upsert, paper plus Arena-only cards]
    dc --> link[Drop cards on neither paper nor Arena; set first release date and default printing]
    link --> tags[Oracle Tags -> replace OracleTag, parents, CardTag in one transaction]
```

- `cards/sync.py` runs the pipeline; the Settings button starts it on a background thread and the page polls `/cards/settings/sync/status/`. A process lock plus a `running` `SyncLog` row prevent two syncs at once; a running sync also holds a PostgreSQL advisory lock, which goes away with the process, so one cut off by closing the app is marked failed and doesn't block the next. Only staff can start one by hand; `serve` starts one in the background if none has succeeded that day.
- `cards/backups.py` makes `pg_dump` files in `BACKUP_DIR`: at the start of each sync, by hand from Settings, and before a collection reset. Restoring loads the file into a second database, then swaps names (the replaced one stays as `<name>_old` until the next restore).
- Each `SyncLog` stores the `updated_at` of the three files used, so an unchanged sync costs one API call.
- Tokens, emblems and art cards are skipped. Cards that exist only on MTG Arena are kept, with their Arena printings marked `digital`; those never match a paper import and can't be added to the paper collection. Cards on neither paper nor Arena (Magic Online avatars, old video game cards) are removed after printings load, unless a deck uses one.
- `Card.arena_rarity` is the card's lowest rarity on MTG Arena (what a wildcard costs), read from every printing's `games`, digital ones included; empty means not on Arena.
- Double-faced, split and adventure cards keep per-face text in `card_faces`; top-level fields join the faces (`{2}{G} // ...`, text separated by `//`).
- Upserts use `bulk_create(update_conflicts=True)` in batches of 1,000. A full sync takes about a minute.

## Data model

| Model | Key fields | Notes |
| --- | --- | --- |
| `Card` | `oracle_id` (PK), name, type_line, oracle_text, mana_value, color_identity, legalities (JSON), is_game_changer, edhrec_rank, first_released_at, default_printing | One row per unique card. Trigram index on name; GIN on color identity and legalities. |
| `Printing` | `scryfall_id` (PK), card, set_code, collector_number, rarity, released_at, images, price_retail(_foil/_etched), tcgplayer_id, prices_as_of | Paper printings, plus `digital` ones for Arena-only cards. Prices are per printing. |
| `OracleTag`, `CardTag` | slug, aliases, parents; card, tag, weight | A tag search includes all sub-tags (`ramp` includes `mana-rock`). Names are matched ignoring spaces and dashes, so `board-wipe` finds `sweeper` through its alias. |
| `SyncLog` | source, status, started_at, finished_at, rows_changed, message, source_versions | Drives the Settings page and the price-age footer. |
| `FormatProfile` | slug, deck_size, deck_size_exact, copy_limit, has_commander, uses_color_identity, sideboard_size, legality_key | Commander and Standard are seeded by a migration. |
| `OwnedCopy` | owner, printing, quantity, condition (NM/LP/MP/HP/DMG), finish (nonfoil/foil/etched), language, location | Unique per owner + printing + condition + finish + language + location. Location is the binder or box. |
| `Deck` | owner, name, format, target_bracket, upgrade_budget, per_card_cap, source_binder | `source_binder` links a deck to the ManaBox binder it is imported from. |
| `Precon`, `PreconCard` | name, set_code, kind, released_at, card_count, cover; card, printing, board, quantity, finish | Every precon deck ever sold, from MTGJSON. Reference data like cards, replaced on each load. |
| `DeckSlot` | deck, card, board (commander/main/sideboard), quantity, preferred_printing, is_proxy, house_rule, finish (nonfoil/foil/etched), tags | References the card, not a copy, so any owned printing can fill it. |
| `ImportBatch` | owner, filename, status, has_binders, rows (JSON), summary | A parsed, matched upload waiting for confirmation; the preview is recomputed from it. |
| `ManaBoxState` | owner, cards (JSON), names (JSON) | What ManaBox had when it and the app last met. |
| `ImportAlias` | owner, name, set_code, collector_number, printing | A hand-picked match for a row the importer couldn't match, reused on the next import. |

### Ownership rules

- Available copies of a card = sum of `OwnedCopy.quantity` across all its printings (two Sol Rings from different sets count as 2).
- Used copies = sum of non-proxy `DeckSlot.quantity` across all decks.
- Used > available: warn and name the decks, e.g. "Sol Ring: own 2, used in 3 decks (A, B, C)".
- `is_proxy` (off by default) marks a slot deliberately shared with another deck; proxy slots never trigger the warning.
- Cards a deck needs that are not owned at all go on the buy list.
- Basic lands are treated as unlimited and never warn.

## Importing

The collection comes from a [ManaBox](https://manabox.app/guides/collection/import-export/) CSV export; ManaBox is the scanner and this app is where decks are worked on; the two are kept in step (see ManaBox sync).

| Importer | Input | Behavior |
| --- | --- | --- |
| ManaBox CSV | Whole-collection export or one binder | Match by Scryfall ID, else set code + collector number, else name. Bring in quantity, finish, condition, language and binder. |
| Text paste | MTGA-style lines (`1 Sol Ring`) | For decklists. Match by name; pick an owned printing when possible. |
| Phone upload | The CSV importer's page, opened from a phone on the home network | Same as the CSV importer. |

- **Preview before saving:** rows added, changed, removed and unmatched. Nothing is written until confirmed.
- **Re-import syncs, never duplicates.** A whole-collection export is the source of truth: cards missing from it are shown as removed and deleted only on confirmation. A single-binder export only touches that binder.
- **Binders can become decks.** In the preview the user ticks which binders are decks; the import creates or updates those decks.
- **Unmatched rows** go to a fix-up list where the user picks the right card.
- **Proxies and wish lists:** rows marked `Proxy` are never counted as owned (a binder imported as a deck gets a proxy slot for them); rows in a binder of type `list` are wish lists and are skipped.
- Scanning tip for old collections: set codes only appear on cards from Magic 2015 on, so older printings need a check that the scanner picked the right set.

A ManaBox collection export has these columns (2026):

```
Binder Name, Binder Type, Name, Set code, Set name, Collector number, Foil, Rarity,
Quantity, ManaBox ID, Scryfall ID, Purchase price, Misprint, Altered, Signed,
Condition, Language, Proxy, Purchase price currency, Added
```

Headers are matched by aliases (`Card name`, `Card number`, `Count`...), delimiters are sniffed (comma, semicolon, tab), text is read as UTF-8 or Windows-1252, and condition / finish / language values are normalized from several spellings, so CSVs from other tools work too. Pasted decklists accept `1 Sol Ring`, `1x Sol Ring`, `1 Sol Ring (CMR) 472 *F*`, `SB:` prefixes and `Commander` / `Deck` / `Sideboard` headings.

## Legality (phase 3, done)

Every deck is checked whenever it is shown, from its format profile and synced legality data (`collection/rules.py`). The deck page lists each problem; hovering one lights up its cards. The deck list marks each deck legal or not, and the edit screen shows the same check.

| Check | Commander | Standard |
| --- | --- | --- |
| Deck size | Exactly 100 including commander(s) | At least 60 |
| Copy limit | 1, except basic lands and cards whose text allows more | 4, except basic lands |
| Sideboard | None | Up to 15 |
| Legality | `legalities.commander` | `legalities.standard` |
| Color identity | Every card within the commanders' combined identity | Not checked |

Flags on a deck: **banned**, **outside color identity**, **over the copy limit**, and **Game Changer count** against the deck's target bracket. The defaults are Wizards' rules of December 14, 2026: no Game Changers in brackets 1–2, up to 3 (no fast mana) in bracket 3, up to 6 (3 fast mana) in bracket 4 and no limit in 5; brackets 1–3 also bar two-card combos and more than one extra-turn card, and 1–4 bar mass land denial. They are settings, so they can follow changes to the [bracket rules](https://magic.wizards.com/en/content/commander-format). A per-card **house-rule override** (a checkbox on the edit screen, shown only for cards that aren't legal) keeps a banned card for games by agreement while still showing it as not legal elsewhere.

Also checked: the commander can be one (a legendary creature, or its text says so), and two commanders must pair (partner, partner with each other, the same partner group, friends forever, choose a Background, a Doctor's companion). Cards whose text allows any number, or up to N copies, get that limit. The bracket estimate is the lowest bracket that allows the deck's Game Changers, fast mana, two-card combos (Commander Spellbook), extra turns and mass land denial (oracle tags). The **Ban list** page (from Cards or Decks) shows a format's banned cards and Commander's Game Changers, which you own, and which of your decks hold them.

## Pricing and selling (phase 4)

- **Prices:** each card shows TCGplayer's low, mid and market price per finish (`TcgPrice`, `cards/tcgplayer.py`), and each printing what Card Kingdom and Mana Pool ask and what Card Kingdom pays in cash (`StorePrice`). Everything that adds up values uses the market price.
- **Worn cards** count for less, in values and in cash offers: LP 80%, MP 70%, HP 50%, DMG 30% (`collection/condition.py`; the first three are what Card Kingdom's price list averages, the last is a guess).
- **Sell list** (`collection/selling.py`, a Collection tab): copies no paper deck plays and no wish list wants, from a minimum price, most cash first, next to the market price. It can keep one of every card, a card marked Keep is never offered, a deck's own box is used last, Sold takes copies out of the collection, and it exports to CSV. English cards only, no damaged ones, no basics.
- **Hunting bulk:** card search by set, rarity and price finds the commons and uncommons worth pulling.

## Analysis and suggestions (phases 5–6)

All local and rule-based, from synced data; only a commander's popular cards (EDHREC) need the network.

**Deck jobs (done):** the deck page counts lands, ramp, card draw, removal, board wipes, protection and tutors from Scryfall's oracle tags, including every tag below them in the tag tree (`collection/roles.py`), against a usual range for 100-card decks (`COMMANDER_DECK_TARGETS` in settings), plus a count per card type. Each count lights up its cards.

**Deck tools (done):**

- **Deck price:** a deck made from a binder counts the copies in its box, each at its own version and finish, so it agrees with the collection; copies the box lacks count as the version shown (`deck_page.mark_box`).
- **Deck page tabs:** Cards, Stats, Test and Info (`templates/decks/view.html`). Grouping and sort (`collection/deck_page.py`) are server-side and remembered in the session; the four card views are one set of markup styled four ways. Stats and Info items filter the Cards tab to their cards.
- **Tokens:** each sync stores the tokens and emblems cards make (Scryfall's related parts) as `Token` rows and `Card.tokens`; the Stats tab lists them with the cards that make them.
- **Mana base (Stats tab):** land count against Frank Karsten's Commander target (31.42 + 3.13 × average mana value − 0.28 × cheap draw and ramp, with a spell that has a land on its back counted as part of a land), which also sets the Lands range on the deck page and in the upgrade plan, colored sources per color against Karsten's table for the deck's hardest card of that color, and lands that enter tapped or make none of the deck's colors (`collection/mana.py`).
- **Draw odds (Test tab):** the chance of seeing at least N lands, cards of a job, or one card by a turn, on the play or the draw, and the land count of the opening seven (hypergeometric, in the browser).
- **Grade:** S to F out of 100 for the basics: lands, colors, jobs, answers to artifacts, enchantments and planeswalkers, curve, tapped lands and, when one is set, the target bracket. A deck that breaks the rules gets F (`collection/grade.py`).
- **Synergy:** a second score for how well the cards work together: cards the commander's decks often run (from the saved EDHREC page), cards on the deck's themes, and ways to win (`collection/synergy.py`). Until the EDHREC pages it needs are saved it shows no grade, since the other parts alone would grade the same deck differently on another computer; the deck page asks for them after it has opened (`decks:synergy`).
- **Find cards by job:** card search filters by job (the same tags), rarity, printed since, only owned, and not in a deck; each job on the deck page links to that search for the deck's colors. **New cards** shows cards printed since the collection's newest printing.
- **Upgrade page** (`deck_upgrades` in `collection/plan_views.py`): on top what a commander deck is short of (lands, each job, a color with too few lands; `find_gaps` in `swap_views.py`), the biggest gap first. Under it the planner's swaps with spare owned cards only (`owned_only`), those that fill the biggest gaps first (`Planner.by_need`), ten shown and the rest behind a button. A gap opens the cards that fix it, to buy too (`?gap=`, `Planner.fixes`).
- **Plan page** (`deck_plan`): the same list with a budget, a price cap, a bracket, themes and another commander to try, and with colors to stay in, tags to have more of or leave out (`collection/wants.py` names the useful Scryfall tags), a limit on swaps and a highest mana value (kept in `Deck.plan_options`), with commander ideas for the themes and the deck's numbers before and after.
- **Put in deck** (`swap_pick` and `swap_make` in `swap_views.py`): on a gap's cards, Browse cards and a deck's wish list. A pop-up offers what could come out (`Planner.cuts_for`), or any other card, or nothing. The old list is saved in History first. Without scripts the link opens the same choice as a page.
- **Better options:** for decks without a commander, in place of the Upgrade page: owned cards that do every job a deck card does, cost no more, are the same kind of card, and are played far more (EDHREC rank); spare copies first (`collection/upgrades.py`).
- **Browse cards:** what other players run with the commander, or in decks of the deck's chosen themes, from EDHREC (`collection/edhrec.py`, `popular_views.py`): one list of picture rows (`cards/_cardrow.html`, shared with the Cards page's list view), filtered by kind, owned or not in the deck, as a list, images or compact. The default order, Best for this deck, is the planner's judgment (`Planner.worth`). `collection/reasons.py` says why each card would suit the deck (jobs it is short of, its themes, a combo it finishes), and for Better options what a swap gains and loses.
- **Compare** two decks side by side, and **History**: the deck's cards are saved before each round of changes, with what changed and a way back (`collection/history.py`).
- **MTG Arena:** a deck is played on paper or on Arena (Historic Brawl, Standard Brawl, Historic, Timeless and Alchemy are Arena-only formats). The Arena collection is a count per card (`ArenaCard`), imported from an Arena collection CSV and kept apart from the paper binders. One Arena copy serves every deck, so Arena decks never warn about sharing; they show the wildcards left to craft by rarity and flag cards that aren't on Arena (`collection/arena.py`). Brackets and Game Changers apply to Commander only.
- **Value history:** `ValueSnapshot` rows (collection, or one paper deck) are taken after each sync and each import, one per day per owner and deck, at retail prices (`collection/values.py`).
- **Rulings:** the sync downloads Scryfall's rulings file too when it's listed (it's optional; a sync without it still works) and replaces every card's rulings.
- **Sets:** the sync also stores Scryfall's set list (`Set`: type, release date, icon). Sets pages count stored printings per set against the printings owned; set symbols are fetched once and kept on disk, served with a no-script policy.
- **Ask AI:** a question about a deck (or the whole collection) goes to Claude with the deck's list, its rule problems and jobs, the owned cards that could go in, commanders it could switch to (for its themes, and owned ones), cards the question names, and up to 100 cards others run with the commander (EDHREC, cached a week), all with rules text and price, or wildcard on Arena; everything else the player owns, in any color or deck, is listed by name; card names in the answer link to their pages. Two ways in, chosen per question when both are set up: the Claude Code command on this computer (`claude -p` with its tools turned off, run from an empty folder, API keys removed from its environment so it uses the Claude plan) or the Anthropic API through the official SDK (`ant auth login` or `ANTHROPIC_API_KEY`). Answers run on a background thread and are kept per deck (`collection/ai.py`). The deck list, those cards and the question are sent to Anthropic, and the commander's name to EDHREC; nothing else leaves the computer.
- **Wish lists:** cards wanted but not owned. ManaBox wish-list binders import into them, a deck can put what it's missing on its own list, and a bought card moves into a binder (`collection/wishlists.py`). `WishList.deck` ties a list to a deck (one each); the hearts on cards load `wishlists.hearts` once and toggle through `collection:heart`.
- **Players:** everyone with a login keeps their own collection and decks; the Players page and card pages share counts only. Staff accounts add players.

**Home page** (`collection/home.py`): the decks, last changed first, each with its grade and the job it scores worst on; then the collection's value and anything waiting (an unfinished import, cards short, price alerts).

**Card search and collection pages:** the filters (`cards/search.py`, `collection/filters.py`) are a plain GET form; with script, `data-livesearch` fetches the same page as they change and swaps in the results. `deck=` means cards that deck could take: its colors, legal in its format, not in it yet. Search's `cmode` says how `colors` are matched; without one (older links and saved searches) it means "these or fewer". The card pop-up flips through whatever list it was opened from, and fetches the next page of results through the pager's `rel` links.

**Building blocks.** Pages are put together from the tags in `cards/templatetags/ui.py`: `head`, `tabrow`, `box`, `rows`/`row`, `tile`, `cardpic`, `popup`, `dropfile`, `banner`, `gradering` and `blank` (for an empty list). Line icons are `{% icon "name" %}` (`cards/icons.py`); Magic symbols come from the Mana font through the filters `mana`, `rules`, `pip` and `typeicon`. Plain words like Cancel and Apply have no icon. They load in every template. `/building-blocks/` (Settings → Building blocks) shows each one with its code. Use one of these before writing new markup, and change its look in the "building blocks" part of `app.css`, once for every page. Text sizes come from the `--f-*` list at the top of that file.

**Tab rows:** the collection's pages share `collection/_tabs.html` and the Decks pages `decks/_dtabs.html`. A `data-inplace` row fetches the page a tab links to and swaps in its `<main>`; without script the tabs are plain links.

**Deck tabs:** every page about a deck extends `decks/_frame.html`, which gives it the deck list, header and tabs (`_sidebar.html`, `_header.html`, `_tabs.html`) of the deck page: Cards, Stats, Test and Info switch in place on the deck page; Upgrade (with Plan and Browse cards beside it, and a button to Ask AI), Combos and Settings are pages of their own. Actions used less often are in the More menu.

**Page panel:** `base.html` puts each page's content in one panel (`.sheet`). A page that is already made of panels, such as the deck page, empties the `sheet` block.

**Deck stats:** mana curve and average mana value; land count and color sources against color requirements; counts of ramp, card draw, targeted removal and board wipes from tags; combos present and one card away; estimated bracket from the Game Changer count plus Commander Spellbook's estimate.

**Combos (done):** a card data sync downloads Commander Spellbook's bulk file at most once a week (36 MB packed) and stores each finished combo and its cards (`cards/combos.py`, or `manage.py sync_combos`). Decks are matched against it here, so no decklist is sent anywhere. The Combos page lists the ones in the deck and the ones a single legal card away (`collection/combos.py`). A combo that also needs a kind of card ("any sacrifice outlet") is listed apart, because the app can't check for that piece, and the planner ignores it; Ask AI is told about the deck's combos.

**Upgrade planner (done, `collection/planner.py`):** picks swaps, a card in and a card out, within a budget and a most-per-card price.

1. Themes: a creature type at least 30% of the deck's creatures share, and Scryfall tags on 5 or more of its cards and 6 times as common as usual.
2. Candidates: the commander's popular cards (EDHREC), spare owned cards, and much-played cards for the jobs the deck is short of and for its themes. All must be legal, in the commander's colors, and inside the target bracket (the one the deck is in now when none is set).
3. Fit: the share of the commander's decks that run the card, its synergy, its general popularity and its themes, less a little for a high mana value. Staples get extra points and lose almost none for being off theme; a card hardly anyone plays gets only part of its theme points; a tutor for any card gets extra.
4. A swap is worth the difference in fit plus what it does for the deck's jobs, less a share for its price. The best one is taken, the counts updated, and so on, up to 15 (40 with a chosen theme or another commander). It stops early when no card left is good enough by itself and clearly better than what it replaces.
5. Lands come first, up to the mana check's target inside the usual range, using at most 35% of the budget; basics fill the rest.
6. The cards coming in and going out are then matched like with like (a land for a land, removal for removal, a creature for a creature, near the same mana value) so the list reads well. The matching only changes how the plan reads, not which cards are in it.
7. Combo pieces, tutors for any card, and cards marked "keep" are never cut. Each swap says why, and the page shows the jobs and grade before and after. Swaps can go on a wish list or straight into the deck (the old list is saved in History first).

**Choosing a theme or commander:** the player can name up to four themes (`collection/themes.py`: EDHREC's own theme tags, or any creature type in the card data) and another commander to try; both are saved on the deck (`plan_theme`, also a deck setting, and `plan_commander`) and change nothing until the swaps are made. A theme's numbers come from EDHREC's page for that theme with that commander, or from its page over all decks when too few play it; the commander's other cards count half. What the theme looks like on cards is learned from the cards its decks play more than others do. With another commander, cards outside its colors go first. With several themes, a card keeps its best numbers and gets extra points for being typical of more than one. The page suggests commanders for the themes, with how many of the deck's cards fit their colors.

**Building a new deck (`collection/build_views.py`):** New deck opens on the player's own legends, or any commander found by name. The planner then fills a deck holding only the commander, from spare cards first and with cards to buy inside the budget, and the basics are shared out again by what the finished list needs. The list is an unsaved draft kept in the page's address (theme, budget, bracket, cards left out); replacing a card leaves it out and plans again. Creating it puts the cards with a free copy in the deck and the rest on the deck's wish list.

Without EDHREC it goes by general popularity and says so. The weights are constants at the top of the file, set by trying real decks.

**Matchup balance:** compare two decks' brackets and stats so games stay even, and optionally build a deck for a second player from spare cards.

## Screens

| Screen | Purpose | Phone |
| --- | --- | --- |
| Cards (search and card page) | Find any card; "do I own this, how many, which decks?" | Designed for phone |
| Collection | Browse and filter owned cards; edit quantity and condition | Usable |
| Deck builder | Edit a deck, see stats, flags and suggestions | Read-only is fine |
| Deck view | Decklist grouped by type in three modes (list, a picture per copy, stacked pictures), mana curve and color charts that highlight their cards, a copyable text list, the owner's other decks alongside | Designed for phone |
| Import | Upload a CSV or paste a list; preview before saving | Designed for phone |
| Sell / keep / hunt / buy lists | Selling decisions and bulk-box pulls | Usable |
| Settings | Sync, last sync date, condition discounts, price thresholds, bracket limits | Usable |

### Look and feel

Server-rendered Django templates with one stylesheet (`static/css/app.css`, dark by default with a light theme) and one small script (`static/js/app.js`) that only adds to pages that already work without it: the theme switch, a card picture on hover, a card details pop-up (`/cards/<id>/panel/`, a fragment of the card page), the deck display modes, chart highlighting and find-in-deck. Card pictures, including the art crops on deck tiles, come through the local image cache.

Other screens:

- **Collection:** a ring shows the collection's value split by binder (the ManaBox location), with one tile per binder showing its most valuable card's art. It has a list view and a pictures view showing price and quantity.
- **Card page:** an art banner, then one row per printing, each with its picture, its normal and foil price, and how many you own, with a filter by set.
- **Explore (precons):** every preconstructed deck ever sold, from MTGJSON's deck files (`AllDeckFiles.tar.xz`, about 150 MB). A real card sync loads it at most once a week (`manage.py sync_precons --force` loads it now): the archive is downloaded to `data/` (gitignored), read as a stream, and deleted; only `Precon` (name, kind, set, date, cover printing) and `PreconCard` (card, printing, board, quantity, finish) rows are kept, linked to our cards. Decks with no card we know are skipped. A precon can be copied to your decks (Commander decks as Commander, Brawl precons as Historic Brawl, the rest as Casual) or added to your collection as a binder named after it; a copy made after that uses the binder.
- **Maybeboard and tags:** the maybeboard is a board (`maybe`) that counts for nothing: `DeckSlot.objects` leaves it out, so ownership, legality, prices, stats, exports and history never see it; only the deck page, the editor and the slot endpoints use `DeckSlot.all_objects`. Pasted lists' Maybeboard/Considering sections go there. Tags are free text per deck card (at most 12, 40 characters each), offered back as suggestions from every tag you've used; the deck groups and highlights by tag. Select mode on the unlocked deck page moves, tags, untags or removes several cards in one request.
- **Decks as places:** a deck made from a binder (`Deck.source_binder`) is where its cards are: the collection lists such places under Decks, by the deck's name, apart from the binders, and `collection/_where.html` labels a copy's place with a deck icon. The deck and its place share a name: renaming the deck renames the place (`binders.sync_deck_place`, unless another binder already has the name) and renaming the place renames the deck (`binders.rename_binder`). Migration 0019 lined up places whose deck had been renamed.
- **Versions:** `cards:versions` renders every printing of a card (newest 400) for the pop-up. Given `slot` (a deck card, unless `locked`) or `copy` (a collection row) owned by the viewer, each picture (`cards/_version_tiles.html`, shared with the copy edit page's Change version dialog, where a picture only fills the form) is a button posting to `decks:slot_version` (sets `preferred_printing` and finish) or `collection:copy_version` (goes through `binders.update_copy`, so it merges with a matching row). A finish the version doesn't come in falls back to one it does. Card pop-ups take `?printing=` to show a particular version; deck and collection cards open on their own.
- **Price history:** `cards.PricePoint` holds one row per printing per day (usd, foil, etched). `collection/prices.py` records it at the end of each sync for tracked printings only (owned, wished, or in a deck: the chosen version, else the card's usual one), so the table grows with what people care about, not with Scryfall's 100k printings. Movers compare each owned copy's finish price now against the last point at least N days old. Wish-list alerts (`WishItem.alert_below`) are checked after each sync and when set; a fired alert keeps its price and time until cleared.
- **Sharing:** `Deck.share_token` (a random UUID) is set while a deck is shared; `/s/<token>/` is the one page that needs no login (it shows the deck only: no binders, ownership or notes), and card pictures are served without login for it. Turning sharing off clears the token, so old links die. Shared decks of other players are listed on Explore → Players' decks and can be copied (all boards, finishes and tags).
- **Foils:** foil and etched copies get a simulated foil look on their pictures (CSS only: a holographic rainbow or a silver sheen, a band of light and fine glitter, drifting on its own and following the pointer). A deck card looks foil when it is marked foil in the editor, when the deck's binder holds a foil copy, or (no binder) when every copy you own is foil. The card pop-up has a Foil button to preview any printing that comes in foil.
- **Search results:** each card shows its cheapest price and how many you own. Cards no format allows (planes, schemes, joke cards) are left out, with a link to show them (`search.playable`). "List every printing" turns the results into printings with their own prices (`search_printings`). Typed filters take several values with commas, and a minus to leave one out; mana costs are matched on the front's cost only (`with_cost`).
- **Deck page:** a sample hand on the Test tab: draw 7, mulligan, or draw a card.
- **Organizing:** this app is where the collection is organized; ManaBox is the scanner. Make, rename (renaming onto another binder merges them) and delete binders; tick cards and move them to another binder or remove them; change counts with +/−; change a copy's version, foil, condition, language or binder; add a card to a binder by name with picture suggestions. Edits apply in place without reloading the page. A binder that a deck was made from is that deck's box: cards added to it or moved in join the deck, cards moved out or removed leave it (collection/binders.py).
- **ManaBox sync, both ways** (`collection/manabox.py`): `ManaBoxState` keeps what ManaBox had at the last import, per binder, and the binders called something else here. The next ManaBox file is merged three ways (what it had, what's here, what it has now), so only what changed in ManaBox comes in, whatever its dates say: new scans, moves and removals. Swaps and moves made here stay; a card changed in both is counted once, going by ManaBox. A file of one binder only speaks for that binder. Treating the file as the whole collection is still a choice, with a warning. The other way, `collection:to_manabox` lists the binders that changed here with a CSV of the cards to add to each (ManaBox's import adds to one binder the player picks) and the cards to take out by hand.
- **Cards follow the deck list:** in a deck with a place of its own, a card added to the list comes out of a binder into the deck, never out of another deck, and a card taken out goes to the biggest binder (`binders.filing`, around swaps, plans, the editor, pasting over a deck and History).
- **Deck editing:** phone-first rows with +/−, board, proxy and remove, plus the same add-a-card box.
- **Binder to deck:** bulk scan a deck into its own ManaBox binder, import, then "Make a deck from this binder" on that binder's collection page (or tick the binder at import). The deck uses the scanned versions, shows foils, and gets its commander picked automatically when only one card can be it (otherwise you tap one). "Update from binder" re-matches the deck after you change the binder.
- **Phones:** the main tabs sit in a bar at the bottom of the screen.

## Phases

Each phase is usable on its own.

1. **Foundation** (done): project, data model, Scryfall sync, card search, card pages, image cache, login.
2. **Collection and decks** (done): importers, collection and deck screens, ownership warnings, proxy flag, `serve` for phone access.
3. **Legality** (done): format checks, Game Changer count, house-rule override, bracket settings, ban list.
4. **Pricing and selling** (done): store prices, price history, alerts, wish lists, exports, buying prices, condition discounts and the sell list.
5. **Analysis** (done): deck stats, tag themes, Commander Spellbook combos and bracket estimate.
6. **Suggestions** (done): budget- and bracket-aware upgrades with proposed cuts; keep list.

Done means every deck owned is in the app, legal or flagged, and the sell list can be trusted.

**Later:** a self-contained Android app; an in-app card scanner (phone photo, read the name, match the printing against Scryfall images); a game log to track balance between decks; competitive Standard suggestions from tournament data.

## Privacy

This repository is public. Nothing personal goes into it: no names, emails, home paths, collection contents or credentials. Secrets live only in `.env`; tests use made-up cards; commits use a no-reply address.

## Glossary and breadcrumbs

- `cards/glossary.py` puts the glossary together from Scryfall's keyword lists (`DATA_DIR/scryfall/keywords.json`, fetched at every sync, so new keywords appear by themselves), the explanations printed in brackets on cards, and `cards/glossary_text.py`, which holds our own wording, the rules guide and the slang. Our wording wins. A new ability word needs a line there; until then it shows without an explanation. The result is cached until the next sync.
- `{{ text|rules:card.keywords }}` links the first mention of each keyword in a card's text; the pop-up's text is in the link (`data-tip`), escaped by the server. Without keywords, `|rules` only formats.
- `{% crumbs %}` in `base.html` draws the Back button and breadcrumbs on every page listed in `ABOVE` (`cards/templatetags/ui.py`). A new page below a main one needs a line there and no back link of its own.

**Symbols in lists:** wherever a card or set is named, `{{ card|cost }}` adds its mana cost (the front face's for two-faced cards) and `{{ printing|seticon }}` the set's symbol in the rarity's color (`cards/templatetags/mtg.py`). Set symbols come from Scryfall; a card sync downloads the ones not here yet (`cards/set_icons.py`).
