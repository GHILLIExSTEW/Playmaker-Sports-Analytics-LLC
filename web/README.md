# React + TypeScript + Vite

## Merchandise

The public `/merchandise` page displays active products and a Custom Stitches
affiliate profile. The partner website is not yet available. Products without
an ordering link show that online checkout is coming soon; existing off-site
ordering links remain available.

The separate `/merchandise/admin` page is not linked from the public shop.
Discord sign-in alone does not grant access: an Owner approves merchandise
manager requests, and database RPCs enforce access to products and sales.
Managers can add products, set stock and record sales. Apply
`supabase/migrations/20261124052300_merchandise_catalog_sales.sql` before
deploying the page, and allow the admin URL as a Discord OAuth redirect.

Square checkout is not integrated yet. Before enabling it, determine shipping
options and rates for the USA, location-based sales tax, product variants, and
the Square account/integration details. Do not treat the manual sales ledger
or off-site links as automatic Square order or inventory synchronization.

## Live membership offer

Public enrollment is open for one HIGHROLLER membership with three billing options:

| Interval | Full recurring price (USD) | Checkout |
| --- | --- | --- |
| 1 month | $19.99 | https://whop.com/checkout/plan_0MxgyyucPbdQZ |
| 3 months | $49.99 | https://whop.com/checkout/plan_sN89nOD7airIA |
| 12 months | $199.99 | https://whop.com/checkout/plan_FAZPnnd4WxDOU |

Each option includes one seven-day trial for eligible first-time subscribers.
The full interval price bills after the trial unless canceled beforehand and
renews at the selected interval until canceled in Whop. Switching billing options
does not grant another trial. Three-month and annual prices are not installments.
After checkout, members join https://discord.com/invite/mwxRsWUp5W and use the
Discord account linked to Whop to sign into the website.

Publishing launch copy does not bypass authentication, age verification,
membership freshness, tool feature flags, or the server-side
`website_membership_config.enabled` gate. If that gate remains disabled, the
website reports premium access unavailable and offers retry/support rather than
claiming checkout is closed. Verify the deployed Whop plan IDs and paid/trial
sync before enabling the gate; do not guess IDs from a checkout slug.

### Deploying recurring subscription trials

Apply migrations in order, including
`supabase/migrations/20261021040000_recurring_subscription_trials.sql`, before
restarting the updated bot. That migration installs the atomic dual-ledger RPC,
allows overlapping subscription IDs, enables the website membership gate, and
sets both database allowlists to the three IDs above for seller
`biz_rCNwfXRlnl0bFU`. No historical plan IDs are retained because there are no
existing customers.

Set **both** bot environment lists to:

```dotenv
WHOP_PAID_PLAN_IDS=plan_0MxgyyucPbdQZ,plan_sN89nOD7airIA,plan_FAZPnnd4WxDOU
WHOP_TRIAL_PLAN_IDS=plan_0MxgyyucPbdQZ,plan_sN89nOD7airIA,plan_FAZPnnd4WxDOU
```

Use the existing Whop API credential, confirm `WHOP_ACCOUNT_ID` matches the seller,
and enable `WHOP_MEMBERSHIP_SYNC_ENABLED=1` on the deployment when ready.
Do not use these overlapping lists with the old bot, which rejects them.
Deploy the website and confirm a real eligible checkout produces `trialing`,
a seven-day current-period window, and the buyer's verified Discord identity;
the local tests use provider fixtures, not live purchases. Paid conversion
requires a matching current-period charge. The five-minute sync must remain
healthy because entitlements expire after 15 minutes without verification.
Local environment edits do not update server variables or apply migrations.

## User Guide

The current Discord, website, research and API guide is
[`Playmaker_Picks_User_Guide.html`](../Playmaker_Picks_User_Guide.html).
It is the canonical content source for both
[`Playmaker_Picks_User_Guide.pdf`](../Playmaker_Picks_User_Guide.pdf) and
[`docs/Playmaker_Bot_User_Guide.pdf`](../docs/Playmaker_Bot_User_Guide.pdf).
The website `/guide` route loads the same HTML content behind
`OperatorResearchAccess` and the protected `operator_user_guide()` RPC;
only verified OPERATOR/Owner access can fetch or render it.
Paid/trial and signed-out users see the access notice, not the guide.
The primary navigation includes **Guide (team only)**.
After editing the HTML, run `scripts/create_user_guide_pdf.py` from the repository
root with the project's Python environment. The generator requires Pillow,
ReportLab and Windows Segoe fonts, and updates both PDF copies and the generated
`20261011230000_operator_user_guide.sql` migration. Apply that migration after
`20261011214000_operator_research_access.sql` in Supabase SQL Editor, then deploy
the frontend. The guide content table has no browser read/write grants.
This guide setup can be rerun: it replaces the singleton content and function,
and reapplies the table/function access restrictions without dropping data.
After this migration has been deployed, publish future content updates in a new
migration rather than modifying an already-applied migration.

## Discord bot recovery

The ballot forum's single pin is reserved for **READ FIRST**; **SHARE SLIPS HERE**
stays unpinned. Deploy the latest `main` and restart the bot if an older process
still reports pin-limit error 30047.

Slip discovery, shared-inbox history and settled-play cleanup retry safe Discord
reads and selected idempotent operations up to twice for rate limits and transient
server errors, including 503. Retries back off and respect numeric `Retry-After`
headers; waits above 60 seconds are left to the existing five-minute reconciliation.
Persistent failures still alert staff. Message/thread creation is not automatically
retried: uncertain sends require inspection to avoid duplicate slips or prompts.

## NFL Matchup Lab

NFL Matchup Lab (`/nfl/lab`) and Data Models (`/models`) require verified
OPERATOR or Owner access. Paid/trial membership alone is insufficient.
Apply `supabase/migrations/20261011214000_operator_research_access.sql`
after the model-history and nflverse migrations, and deploy the frontend.
Research RPCs enforce the same role check server-side, using the existing
fresh bot-verified Discord roster and account verification checks. Scores
and schedules remain public.
Research navigation links are labeled team-only; they lead to the role check
rather than granting access. Signing in alone does not grant research access.
Active access is checked once and cached in sessionStorage for the current tab,
including reloads. Closing the tab ends this cache. Sign-out, account changes,
profile updates, and membership expiry invalidate it; manual Retry checks again.
There are no periodic or focus role checks. Role removal still denies new
protected database requests, but already displayed data may remain until the
tab closes. The cache is only a UI convenience, not server authorization.
Checks time out after ten seconds.

Visit `/nfl/lab` from the Sports dropdown or NFL scores page. The lab reuses
the existing public API-Sports NFL cache for schedules and scores, and adds
nflverse play-by-play team efficiency data. All RPC pages are fetched before
deriving a team's same-season/same-stage completed-game record, home/away
splits, last-five results, scoring averages and days between kickoffs. Only
FT/AOT games strictly before the selected kickoff with both scores count.
Offensive EPA/play and success rate, plus defensive EPA/success allowed, are
aggregated over up to 10 prior regular-season games. Same-day games are excluded
to avoid including results that may not have been available at kickoff; at least
3 prior games are required. Source sync timestamps, sample sizes, empty data
and failures are displayed. Historical views are not point-in-time backtests.

Apply `supabase/migrations/20261011180000_nflverse_team_efficiency.sql` before
deploying the efficiency panel. Install `nflreadpy` from `requirements.txt` and
restart the bot; its regular NFL sync loads the current and prior seasons and
upserts team-game metrics independently of API-Sports sync success or quota.
The nflverse data is licensed CC-BY 4.0; the page
links to nflreadpy/nflverse attribution.

The calculator accepts manually entered American odds/stake and an optional
user-estimated probability. It shows implied/break-even probability, payout,
and expected profit conditional on that estimate; no no-vig or model forecast
is claimed. CSV downloads include matchup summaries, season game rows and
calculator inputs/outputs; exported string formulas are neutralized for Excel.
Injuries, weather, live prices and player projections are explicitly unavailable.
Confirm API-Sports licensing allows this data's public display/download before
production rollout. No live provider/licensing approval is claimed here.

## Sports Data Models

Discord `/model` is restricted to current OPERATOR/Owner members in the guild's
Laboratory channel (`CONFIRMATION_CHANNEL_ID`) or the research desk
(`RESEARCH_CHANNEL_ID`) and its threads.
Choose a league dropdown, enter an Eastern-time game date and optional team
filter in a modal, then choose a game from paginated dropdowns and type `POST`
in the confirmation modal. Picker messages are private; the finished report
posts in the current channel or thread. Roles, channel, and picker ownership are checked
at every step. Snapshots expire after three minutes and cannot be posted twice.

The command refreshes the selected competition's current and prior seasons
directly from API-Sports, follows all reported pages, and persists refreshed
games. `API_SPORTS_BUDGET_ENABLED=true` and `API_SPORTS_KEY` are required.
These staff requests use the shared automated daily allowance, not member
refresh quotas; only one command refresh runs at a time. Provider/quota failures
are reported explicitly without a cached-success fallback. Only the six
supported model competitions are offered. The report uses the same ratings
model as the website (see below), including market comparison, inputs and the
league's backtest track record.
Restart the bot to register `/model`.

Discord `/league_model league: date:` uses the same access rules. Choose a
league from the dropdown and a date from the suggested list (yesterday through
the next two weeks, Eastern time) or type `YYYY-MM-DD`; Discord has no native
calendar picker for slash commands. The bot reads stored league history and
model inputs from Supabase (no API-Sports requests), runs the ratings model, and
posts one PNG model card per game in the current channel or thread (batches of
10 images). Games without enough history show an explicit no-projection card.

Visit `/models` for ratings-model projections across NFL, NBA, MLB, NHL, NCAA
football, and NCAA men's basketball (API-Sports basketball league 116). Apply
`supabase/migrations/20261011170000_sports_model_history.sql` and
`supabase/migrations/20261014120000_sport_model_projections.sql` before
deploying the page. The bot backfills the most recent completed and current season for
each competition, follows provider pagination, and persists its cursor so
interrupted history syncs resume on the next daily run. API request reservations
continue through the shared API-Sports budget when it is enabled.
Initial season requests omit `page` for endpoints that do not accept it;
additional pages are requested only when the provider reports them. NHL history
uses the integer starting year (e.g. `2025` for 2025–26), while basketball uses
split-year seasons. The default
database budget originally allowed 80 automated calls per product per UTC day.
Apply `supabase/migrations/20261011193500_shared_api_daily_budget.sql` to replace
that automated cap with a shared 7,500-call ceiling across all API-Sports
products per UTC day, including member single/batch reservations. Existing
usage counts toward the ceiling; restarting the bot does not reset it.
Member limits remain 20 calls per product/day, five calls per user/day, and
a five-minute per-product cooldown. Keep `API_SPORTS_BUDGET_ENABLED=true` to
enforce these limits. This budget covers this bot's reserved requests, not
provider usage from external applications using the same key.

### Ratings model (ratings-v2)

`src/services/model_engine.py` is the single source of truth for the site and
both Discord commands. Each team carries offensive and defensive ratings that
update after every game, adjusted for opponent strength and a learned home
advantage and partially regressed between seasons. Learned adjustments cover
rest days/back-to-backs, travel distance between venues, and outdoor weather
(Open-Meteo; NCAA has no venue data). NFL play-by-play EPA is used only when it
improves the tuning-window log loss (currently it does not). NFL players listed
Out or Doubtful lower their team's projection by fixed position weights, a
heuristic rather than a depth-chart model. Hockey and baseball use a Poisson
score model; football and basketball use a calibrated normal margin. At least
three prior games per team and 30 league games are required, otherwise no
projection is shown. NFL preseason games are excluded from history.

Consensus sportsbook moneyline (no-vig), spread and total are shown for
comparison with the model edge, cover and over probabilities; market prices are
never projection inputs and cannot be backtested. A walk-forward backtest
projects every past game using only earlier information, tunes on the earlier
half and reports the later half against the old score-only baseline.

The `ModelProjections` cog (`src/model_projections.py`) stores projections in
`sport_model_projections` every 30 minutes for games from one hour before now
through 14 days ahead. Odds refresh hourly for league-paged sports and every six
hours per game for NFL/NCAA football; NFL injuries and rosters every six hours;
weather every three hours (set `OPEN_METEO_API_KEY`; without it weather is
skipped, and history only reaches back 92 days). Backtests rerun daily at
6:45 AM Eastern into `sport_model_backtests`, retrying a missing report at most
every 12 hours. Failing inputs are isolated and staff alerts are throttled to
one per job every six hours. The site reads the operator-only
`operator_sport_model_projections(p_competition)` and
`operator_sport_model_backtest(p_competition)` RPCs.

Non-NFL provider placeholder games with missing team names or zero team IDs are
excluded from selections and history.
Duplicate provider fixtures with identical start times and home/away teams are
merged across IDs and seasons before selections or history calculations.
Scored finals take precedence, then the newest sync. The model is experimental
and not a betting recommendation.

## Live Results Setup

The homepage settled ledger includes all published settled results without a
sport filter, paginated at ten plays per page with Previous/Next controls.
The dedicated results page retains its sport filters.

The public site reads settled play records through the restricted Supabase
`public.public_settled_results()` RPC. It returns only posted, settled plays
and fields needed for the public ledger and capper summaries. Open plays,
Discord IDs, message IDs, and account data are not exposed.

1. In Supabase Dashboard, open **SQL Editor** and run
   `supabase/migrations/20260930230000_public_settled_results.sql` from the
   repository root.
2. Run `supabase/migrations/20260930240000_public_capper_avatars.sql` to add
   public avatar support to capper pages.
3. Copy `web/.env.example` to `web/.env.local`; set the project URL and public
  anon/publishable key from **Project Settings → API**.
4. Restart Vite after changing local environment variables.

The public key is intended for browser use. Never put the bot's `service_role`
key in a `VITE_*` variable, website setting, or frontend source. The SQL
function grants anonymous access only to the restricted settled-results query.

## Brand Logo

Homepage sections render visibly without scroll-triggered opacity gates,
including the lazy-loaded personalized board. The hero entrance animation
remains; scrolling, direct section links and route navigation do not depend on
an intersection observer to make content readable.

The transparent brand mark is stored at
`website-assets/brand/playmaker-mark-transparent-512.webp` in the dedicated
public Supabase Storage bucket. The existing `Media` bucket remains private.
The site uses the public logo URL by default and falls back to the optimized
local WebP in `web/public/playmaker-mark-transparent.webp` if storage is unavailable. Apply
`supabase/migrations/20260930250000_website_assets_bucket.sql` when setting up a
new Supabase project.

The homepage hero uses the transparent arched artwork derived from
`src/Media/logo_transparent.png`, served as
`website-assets/brand/playmaker-arch-transparent-1024.webp` with a bundled
fallback at `web/public/playmaker-arch-transparent.webp`.

### Link previews and icons

Chat apps and social crawlers (Discord, iMessage, WhatsApp, Slack, X, Facebook,
Android share sheets) do not run JavaScript, so the preview tags are static in
the `web/index.html` head: Open Graph and Twitter Card tags pointing at the
absolute `https://playmakersportsanalytics.com/og-image.jpg`, plus
`favicon.ico`, the iOS `apple-touch-icon.png`, the Android Chrome icons and
`manifest.json`. The manifest sets `"display": "browser"` so home-screen
shortcuts keep opening in the normal browser; standalone mode has not been
tested with the Discord sign-in redirect.

All of these images are generated from
`web/public/playmaker-arch-transparent.webp`. After changing the logo, run
`python scripts/generate_brand_assets.py` from the repository root (it needs
Pillow from `requirements.txt`) and commit the results. Preview images must be
JPEG or PNG (not WebP or SVG), about 1200×630 and under 300 KB. Touch icons are
opaque because iOS fills transparent pixels with black.
`web/tests/link-previews.test.mjs`, part of `npm run test:unit`, checks the
tags, file types and sizes, and that every referenced file exists in
`web/public` with an extension the Amplify rewrite below serves directly.

Platforms cache previews per URL, so an already-shared link can keep its old
preview. After changing the artwork, re-share with a different query string
(for example `?v=2`) or use Facebook's Sharing Debugger **Scrape Again**.

## Capper Pages

The header's **Cappers** link opens `/cappers`, a dedicated public directory
of current Discord OPERATOR cappers with settled performance summaries and
links to individual profiles. The same listing remains on the homepage at
`/#cappers`. Profile **All cappers** links return to the dedicated directory.
The directory displays loading, empty and retryable error states; performance
figures appear only after the settled record loads successfully.

The website lists Chief as **showtime**, with an SVG wordmark based on the
capper's supplied lettering. New profile links use `/cappers/showtime`; existing
`/cappers/chief` bookmarks open the same profile. The stored capper name stays
unchanged for picks, favorites, stats, and editing permissions. The wordmark is
white by default like every other capper name, and on the capper page it follows
the saved **Display name color** like any other heading.

Apply `20261008120000_capper_full_appearance.sql` after background colors for
separate name/link/body colors, heading-font choices, an optional banner image
and section ordering. Uploads support banners (1600px) and avatars (512px);
both use the existing owner-restricted Supabase folder. Colors default to
automatic contrast unless customized. The four record/content sections remain
present, and rearranging them also rearranges keyboard/DOM order.

Apply `20261008110000_capper_background_color.sql` after Owner-role editing
for persistent per-capper background colors. The page editor includes **Page
background color**; header/navigation and other pages keep the site-wide theme.
Foreground text adjusts for light/dark backgrounds, while pick cards retain
their readable dark surfaces.

Apply `20261008100000_owner_role_page_editing.sql` and deploy/restart the bot
for Discord Owner role `1347741218158678097` to edit every capper's page
settings and open-pick insights. Ownership is checked against the fresh
bot-synced role roster, not editable auth metadata. Ordinary OPERATORs still
edit only their own content. Owner uploads stay in their own avatar folder.

Apply `20261008090000_website_capper_insight_editing.sql` after the insight
and page-settings migrations for **Add your insight / Edit your insight**
controls on the author's open picks. They appear on both the capper page and
expert board, require verified OPERATOR ownership and member access, and update
the same justification used by the Discord modal. Settled picks are not editable.

Apply `20261008070000_capper_page_settings.sql` to enable owner customization.
Verified Discord owners currently in the OPERATOR roster can edit their page's
accent color, bio, HTTPS profile image URL and Website/X/Instagram/Discord links
from **Edit your capper page**. These settings are public; picks, names and
performance records are not editable. Database ownership checks run on every
save, and raw settings access is denied. Apply `20261008080000_capper_avatar_uploads.sql`
for direct PNG/JPEG/WebP uploads into the existing public `website-assets`
bucket. Images up to 10 MB are resized to 512px and converted to WebP;
each owner can manage only their own avatar folder. HTTPS image URLs remain
an alternative. Clearing the upload and image URL restores the default avatar.

Each capper has a URL at `/cappers/<slug>` with their current Eastern calendar year's
settled record, cumulative net-unit graph, sport-by-sport net graph, and individual results ledger.
Apply [the annual records migration](../supabase/migrations/20261213044000_annual_capper_records.sql)
before deploying the website. `current_capper_record_results()` serves the homepage,
directory and profiles; the official team ledger and open picks do not reset.
The year follows first settlement, including on reopen/regrade. The migration seeds
existing settled plays from their saved settlement timestamps. The private
`capper_annual_totals` view retains correctable totals by user ID, year and record type
from the settlement ledger without a January batch job. Later years' tracking-start
changes do not change a closed year's eligibility. Capper net
units are calculated from posted stake and odds; personal capper plays over 3u
are excluded from public history. New capper submissions are limited to 3u.
To show a
capper's own image instead of the generated initials avatar, set their approved
HTTPS image URL in `public.users.public_avatar_url`. Only this dedicated avatar
field is returned by the public results function.

For AWS Amplify, add `VITE_SUPABASE_URL` and `VITE_SUPABASE_ANON_KEY` as
environment variables. These values are public in the browser build; data
access remains restricted by the RPC and its grants. In **Hosting → Rewrites
and redirects**, use the single-page-app rewrite from the AWS documentation so
direct visits, bookmarks and shared links to capper pages load the SPA with a
`200` status (some link-preview crawlers skip pages that return `404`). Set the
source address to the following expression, the target to `/index.html` and the
type to `200 (Rewrite)`:

```text
</^[^.]+$|\.(?!(css|gif|ico|jpg|js|png|txt|svg|woff|woff2|ttf|map|json|webp)$)([^.]+$)/>
```

Do not use a plain `/<*>` rewrite with status `200`: it also rewrites
JavaScript, CSS and images, including the link-preview image, to `index.html`.
Keep new static files in `web/public` to the extensions listed in that
expression.

## Member Accounts

1. Run `supabase/migrations/20260930270000_member_accounts_favorites.sql`, then
  `supabase/migrations/20260930280000_member_profile_controls.sql` in Supabase
  SQL Editor.
2. In Supabase **Authentication → Providers**, enable Discord and enter the
  Discord application's client ID and newly rotated client secret. Repeat the
  secret step every time **Reset Secret** is clicked in the Discord portal;
  otherwise sign-in fails with `Unable to exchange external code`, which the
  account page now displays. The bot does not use the client secret.
3. Copy the Supabase Discord callback URL shown for the provider (typically
  `https://<project-ref>.supabase.co/auth/v1/callback`) into Discord Developer
  Portal → OAuth2 → Redirects. Do not use the website's `/OauthURI/redirect`
  path as the provider callback.
4. In Supabase **Authentication → URL Configuration**, set the production Site
  URL to `https://playmakersportsanalytics.com` and allow the production and
  local `/account` redirect URLs.

Members can edit their display name, profile handle, avatar URL, and time zone;
opt into a public `/members/<handle>` profile; and choose favorite sports and
cappers. Favorites remain private unless the member explicitly enables public
profile sharing. Account export downloads those member settings as JSON, and
account deletion removes the auth identity and its saved preferences. Alert
toggles are saved as preferences, but delivery channels are not implemented yet.

The account page signs members in with Discord. It sends date of birth to the
`verify_member_age` database function, which checks the 21+ threshold and saves
only a verification timestamp; it does not store the birth date. Favorites are
available only after verification and are restricted to the signed-in user by
row-level security. This is self-attested age verification, not an identity or
document verification service.

## Current Picks and Verified Website Access

Apply `20261008050000_capper_insights.sql` after the access/team migrations
and deploy the matching bot. Current pick cards are compact, with a collapsed
**Capper insight** disclosure only when the author supplied justification.
The RPC's `analysis` field now contains only that separate authored text;
extracted slip selections are never presented as reasoning. This applies to
the expert board and embedded capper-page feed. Insight is restricted to the
existing member entitlement checks and is not added to public settled results.
The bot requests it in the confirmation channel through an author-only button
and private modal. A play manager can run `/request_insights` for existing open
picks. See the deployment guide for migration order and rollout checks.

Apply `20261008030000_operator_website_access.sql` after the owner-preview
migration and deploy the matching frontend to allow age-verified OPERATOR
members to view picks while enrollment is closed. Access is resolved using
provider-managed Discord identity and the fresh bot roster, not editable role
metadata. Apply `20261008040000_operator_highroller_benefits.sql` to include
stats/vault access and membership reconciliation. The UI displays complimentary
HIGHROLLER team access, not paid access. Benefits have no scheduled expiry
while the OPERATOR role remains verified; removing the role removes team access.
Existing independent paid/trial/owner entitlements are preserved. No Whop
payment or trial claim is fabricated.

For owner-only prelaunch testing, apply
`20261008020000_owner_website_preview.sql`. It permits only the verified owner
Discord identity with completed age verification and a current seller-matched
owner grant through the closed launch gate. Paid/trial enrollment remains
closed; leave the membership config disabled. Current-picks access still
requires a fresh OPERATOR roster. This does not substitute for live launch tests.

Capper eligibility now follows the Discord OPERATOR/tracker role, not merely
having published plays. Apply `20261008010000_operator_capper_roster.sql` after
the member-picks migration and deploy the bot's five-minute roster sync.
Role `1328120848992960543` is the configured default. A missing/stale roster
produces an explicit error; it never lists all historical authors as cappers.
Historical settled results are preserved independently.
An unavailable roster blocks capper choices only, not member profile settings,
age verification, or membership status. The account page shows the roster
error with a retry action; other account-load errors include their database
message so missing schema/grants can be diagnosed.

Apply `supabase/migrations/20261008000000_website_member_picks.sql` after the
existing account, Whop paid, owner-grant, and full-trial migrations. It adds the
optional `users.public_avatar_url` column if missing; the older public-avatar
migration is still needed to include avatars in the public settled-results RPC.
The new
`/picks` board filters published open official plays by sport and capper.
Capper pages include their current board, even before their first settled
result. The public directory exposes only author names and approved avatars;
performance metrics and the public ledger still use settled results only.
The homepage and primary navigation link to the board.

Apply `20261029040000_capper_play_card_frames.sql` to enable capper play-card
frames. Cappers can upload a transparent PNG/WebP frame from their page editor,
preview and download a sample card, then save it for new personal plays.
Generated cards keep the frame selected when each play was recorded, including
settlement refreshes; changing or removing a frame does not change older cards
or official team picks. Superseded frame files are retained because existing
plays may still reference them.

New-play publication includes the saved structured leg records so Discord cards
can resolve API-Sports team/player artwork instead of unnecessarily using the
server icon. Existing cards with a saved fallback upgrade their artwork when
regenerated with their stored legs; deploying the fix does not edit old posts.

Website premium access was **disabled by default** in the initial schema. The database-owner/service
configuration is `public.website_membership_config`; clients cannot read or
change it. Copy the seller and the **complete** bot `WHOP_PAID_PLAN_IDS` and
`WHOP_TRIAL_PLAN_IDS` allowlists into this configuration before enabling it.
The recurring-subscription migration above replaces the original seed with
the three confirmed plans and enables access. Built-in trial subscriptions
intentionally appear in both lists: `trialing` needs verified trial evidence,
while paid access requires a current-period charge. Arbitrary free plans must
not be added to the paid list. See the deployment steps above.

`website_member_access()` resolves the signed-in user's provider-managed
`auth.identities.provider_id` for Discord, not editable user metadata or
Discord roles. It requires age verification and a seller/plan-scoped verified
paid snapshot, an eligible matching seven-day trial claim, or a current
explicit owner HIGHROLLER grant. Paid/trial snapshots older than 15 minutes
fail closed, as do expired or revoked access and future verification timestamps
more than five minutes ahead. The account page shows this verified access
instead of a static "No paid plan" placeholder.

`member_current_picks()` rechecks access on every request and rejects ineligible
users. It excludes unpublished drafts, settled/inconsistent records, and
duplicate message records. Only display fields are returned, not Discord or
message identifiers. Source play/user/history tables have their browser grants
revoked, preserving service-role access and the restricted public RPCs.
No slip-image reveal, reaction requirement, or change to Discord Tail tracking
is included. Event times and live status are not inferred from publication time.

The browser checks active access once per tab session and preserves it across
navigation and reloads using sessionStorage. It does not recheck access every
30 seconds or on focus. Sign-out, account/profile changes, explicit Retry, and
exact pass expiry invalidate the cached access. Every new protected database
request still enforces current access; previously viewed content cannot be
retroactively erased from memory or saved copies.

Validation from `web/`:

```powershell
npm.cmd run test:access
npx.cmd playwright install chromium --only-shell
npm.cmd run test:picks
npm.cmd run build
npm.cmd run lint
```

The access suite executes the real migrations in isolated embedded PostgreSQL
(PGlite), with synthetic OAuth identities and entitlements. Browser tests use
mock API responses and a dedicated localhost port. Neither suite writes to
production or proves live Discord OAuth, Whop purchases, role mappings, or
provider approval.

## NFL API-Sports Feed

1. Run `supabase/migrations/20260930260000_api_sports_nfl.sql` in Supabase SQL
  Editor. It creates private cache tables and public read-only RPCs.
2. Add `API_SPORTS_KEY` to the Proxmox bot's `/opt/discord-bot/.env`. Keep this
  key server-side; never add it to Amplify or a `VITE_*` variable.
3. Deploy/restart the bot. It performs an initial sync, then a daily sync at
  6:10 AM Eastern for the full-season schedule, standings, and teams: three
  API requests per successful daily sync.
4. During cached game windows only, the bot checks scores every 15 minutes with
  one date-scoped request. Outside those windows it makes no live-score calls.

The website reads `public_nfl_games`, `public_nfl_standings`, and
`public_nfl_data_status` from Supabase. It never calls API-Sports directly.

## Multi-Sport API-Sports Events

The homepage sports board fetches all 11 connected sport caches independently
and provides a selector for every catalog sport. It highlights up to three
near/in-progress, upcoming, then recent completed events for the selected sport,
with Eastern times, cached sync timestamps and links to its sports center.
Within each live/upcoming/recent group, recognized U.S.-based leagues rank
first, followed by international events as fallback; chronological ordering
is preserved within each priority. NFL and NCAA football are U.S. feeds.
Other sports use exact, sport-specific league-name aliases (including MLS,
NWSL, USL, NBA/WNBA, MLB, NHL and U.S. hockey leagues). Cross-border leagues
such as MLS/NHL are included. Unknown or ambiguous names are not assumed to
be U.S. leagues. Sport center pages remain unfiltered.
Failures are retryable and isolated by sport; Cricket and Cycling explicitly
show that no feed is connected. Homepage and sport pages share paginated,
deterministically ordered event fetching to avoid truncating large schedules.
This does not introduce browser-side provider requests.

MMA maps `fighters.first` / `fighters.second` to the displayed participants,
using the fight-card slug for the league label and category for the round.
Apply `supabase/migrations/20261010153000_repair_mma_fighter_names.sql` to repair
existing cached fights from their saved provider responses without API calls.
Deploy the updated bot mapper so future syncs retain those names.
Homepage, sport-center and NFL data consumers omit placeholder matchups
(`Home vs Away`, including `vs.`/case variants, and unnamed TBD participants)
before selecting highlights or schedule groups. Formula 1 races remain visible.

1. Run `supabase/migrations/20260930300000_api_sports_multi_event_cache.sql` in
  Supabase SQL Editor. It creates a private event cache and a public read-only
  RPC.
2. Run `supabase/migrations/20260930310000_add_ncaa_public_event_feed.sql` to
  expose the dedicated NCAA feed through that RPC.
3. The Proxmox bot uses `API_SPORTS_KEY` from its server-side `.env`; never put
  this key in Amplify or a `VITE_*` setting.
4. The daily sync requests a rolling seven-day schedule for each reachable
  date-based API, plus the current Formula 1 season. Live scores are refreshed
  every 15 minutes only for sports with a cached game near/in progress.
  Formula 1 uses a season-scoped refresh during those windows because its
  configured race endpoint is season-based, not date-based.

Connected product feeds currently include Football, Basketball, Baseball,
Hockey, Rugby, Handball, Volleyball, Formula 1, MMA, and NCAA football.
American Football uses the dedicated NFL feed above, while NCAA has its own
`/sports/ncaa` page backed by the American Football NCAA league filter. Sports
with multiple leagues, including Hockey, show league tabs before their
round/week schedule tabs. Cricket and Cycling remain listed but their
configured API-Sports hosts did not resolve during setup, so those pages show
that their feed is unavailable instead of fabricating data. API-Sports access
depends on the account's subscription.

This template provides a minimal setup to get React working in Vite with HMR and some ESLint rules.

Currently, two official plugins are available:

- [@vitejs/plugin-react](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react) uses [Oxc](https://oxc.rs)
- [@vitejs/plugin-react-swc](https://github.com/vitejs/vite-plugin-react/blob/main/packages/plugin-react-swc) uses [SWC](https://swc.rs/)

## React Compiler

The React Compiler is not enabled on this template because of its impact on dev & build performances. To add it, see [this documentation](https://react.dev/learn/react-compiler/installation).

## Expanding the ESLint configuration

If you are developing a production application, we recommend updating the configuration to enable type-aware lint rules:

```js
export default defineConfig([
  globalIgnores(['dist']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      // Other configs...

      // Remove tseslint.configs.recommended and replace with this
      tseslint.configs.recommendedTypeChecked,
      // Alternatively, use this for stricter rules
      tseslint.configs.strictTypeChecked,
      // Optionally, add this for stylistic rules
      tseslint.configs.stylisticTypeChecked,

      // Other configs...
    ],
    languageOptions: {
      parserOptions: {
        project: ['./tsconfig.node.json', './tsconfig.app.json'],
        tsconfigRootDir: import.meta.dirname,
      },
      // other options...
    },
  },
])

```

You can also install [eslint-plugin-react-x](https://npmx.dev/package/eslint-plugin-react-x) and [eslint-plugin-react-dom](https://npmx.dev/package/eslint-plugin-react-dom) for React-specific lint rules:

```js
// eslint.config.js
import reactX from 'eslint-plugin-react-x'
import reactDom from 'eslint-plugin-react-dom'

export default defineConfig([
  globalIgnores(['dist']),
  {
    files: ['**/*.{ts,tsx}'],
    extends: [
      // Other configs...
      // Enable lint rules for React
      reactX.configs['recommended-typescript'],
      // Enable lint rules for React DOM
      reactDom.configs.recommended,
    ],
    languageOptions: {
      parserOptions: {
        project: ['./tsconfig.node.json', './tsconfig.app.json'],
        tsconfigRootDir: import.meta.dirname,
      },
      // other options...
    },
  },
])

```
