import { expect, test, type Page } from "@playwright/test";

// Every page reads the forecast the cycle setup issued from the ECMWF mirror.

async function noHorizontalScroll(page: Page) {
  const overflow = await page.evaluate(
    () => document.documentElement.scrollWidth - window.innerWidth,
  );
  expect(overflow).toBeLessThanOrEqual(1);
}

async function mapLoaded(page: Page, name: string | RegExp) {
  const map = page.getByRole("img", { name }).first();
  await expect(map).toBeVisible({ timeout: 60_000 });
  await expect
    .poll(() => map.evaluate((img: HTMLImageElement) => img.naturalWidth))
    .toBeGreaterThan(500);
}

/** Opens a folded section by its heading and returns it. */
async function unfold(page: Page, name: string | RegExp) {
  const section = page
    .locator("details.card")
    .filter({ has: page.getByRole("heading", { name }) });
  await section.locator(":scope > summary").click();
  return section;
}

test("the home page leads with this week's outlook", async ({ page }) => {
  await page.goto("/");
  // The hero is the live map with the forecast period as its title.
  await expect(page.getByRole("heading", { level: 1 })).toHaveText(
    /^\d{1,2}(–| [A-Z][a-z]+ – )\d{1,2} [A-Z][a-z]+ \d{4}$/,
  );
  const layers = page.getByRole("group", { name: "Forecast layer" });
  await expect(layers.getByRole("button", { name: /^MBC$/ })).toHaveAttribute(
    "aria-pressed",
    "true",
  );
  // The hybrid is not produced yet, so its layer is offered as in progress.
  await expect(
    layers.getByRole("button", { name: /MBC \+ AI\/ML/ }),
  ).toBeDisabled();
  await expect(page.locator(".country-card")).toHaveCount(11);
  await expect(page.getByText("Wettest country").first()).toBeVisible();
  // No marketing blocks: the forecast, the countries and the bulletin.
  await expect(page.locator("section.trust")).toHaveCount(0);
  await page.setViewportSize({ width: 390, height: 844 });
  await noHorizontalScroll(page);
});

test("a header menu opens on click and its pages are links", async ({
  page,
}) => {
  await page.goto("/");
  // Forecast data appear after hydration; background basemap requests need not finish.
  await expect(page.locator(".country-card")).toHaveCount(11);
  const nav = page.getByRole("navigation", { name: "Main" });
  const forecasts = nav.getByRole("button", { name: "Forecasts" });
  await forecasts.click();
  await expect(forecasts).toHaveAttribute("aria-expanded", "true");
  // Moving the pointer away keeps a clicked menu open.
  await page.mouse.move(5, 600);
  const archive = nav.getByRole("link", { name: "Forecast archive" });
  await expect(archive).toBeVisible();
  await archive.click();
  await expect(page).toHaveURL(/\/forecasts\/archive$/);
  // A second click closes it; Escape does too.
  const tools = nav.getByRole("button", { name: "Operations" });
  await tools.click();
  await expect(nav.getByRole("link", { name: "Data sources" })).toBeVisible();
  await tools.click();
  await expect(nav.getByRole("link", { name: "Data sources" })).toBeHidden();
  await tools.click();
  await page.keyboard.press("Escape");
  await expect(tools).toHaveAttribute("aria-expanded", "false");
  // Every page is in the menus: the member states under their own heading.
  await nav.getByRole("button", { name: "Countries" }).click();
  await expect(nav.getByText("Member states", { exact: true })).toBeVisible();
  await nav.getByRole("link", { name: "South Sudan" }).click();
  await expect(page).toHaveURL(/\/countries\/south-sudan$/);
  await nav.getByRole("button", { name: "Countries" }).click();
  await nav.getByRole("link", { name: "All member states" }).click();
  await expect(page).toHaveURL(/\/countries$/);
});

test("the site language changes the menus and the Copilot's language", async ({
  page,
}) => {
  await page.goto("/forecasts/archive");
  // The page banner renders once the page is live.
  await expect(
    page.getByRole("heading", { level: 1, name: "Forecast Archive" }),
  ).toBeVisible();
  const nav = page.getByRole("navigation", { name: "Main" });
  await page.locator(".utility").getByLabel("Site language").selectOption("sw");
  await expect(nav.getByRole("button", { name: "Utabiri" })).toBeVisible();
  await expect(
    page.getByRole("heading", { level: 1, name: "Hifadhi ya utabiri" }),
  ).toBeVisible();
  // The choice is the Copilot's answer language too, and it lasts across pages.
  await page.goto("/copilot");
  await expect(nav.getByRole("link", { name: "Msaidizi" })).toBeVisible();
  await expect(
    page.locator(".utility").getByLabel("Site language"),
  ).toHaveValue("sw");
  await page.locator(".utility").getByLabel("Site language").selectOption("en");
  await expect(nav.getByRole("link", { name: "Copilot" })).toBeVisible();
  // On a phone the choice sits in the folded menu.
  await page.setViewportSize({ width: 390, height: 844 });
  await page.getByRole("button", { name: "Open menu" }).click();
  await expect(nav.getByLabel("Site language")).toBeVisible();
  await noHorizontalScroll(page);
});

test("rainfall monitoring shows the newest dekad of all five estimates", async ({
  page,
}) => {
  await page.goto("/monitoring");
  await expect(
    page.getByRole("heading", { level: 1, name: "Rainfall Monitoring" }),
  ).toBeVisible();
  await expect(
    page.locator("tbody tr").filter({ hasText: "Kenya" }).first(),
  ).toBeVisible();
  await expect(
    page.getByRole("button", { name: /Percent of normal/ }),
  ).toBeDisabled();
  await expect(
    page.getByRole("heading", { name: "Percent of normal" }),
  ).toBeVisible();
  // TAMSAT, ARC 2.0, RFE 2.0 and GPM IMERG are one switch away, compared with CHIRPS.
  const estimate = page.getByRole("combobox", { name: "Rainfall estimate" });
  await estimate.selectOption({ label: "TAMSAT" });
  await expect(page).toHaveURL(/source=tamsat/);
  await expect(page.getByText(/TAMSAT v3\.1/).first()).toBeVisible();
  await expect(
    page.locator("tbody tr").filter({ hasText: "Kenya" }).first(),
  ).toBeVisible();
  const compare = page.locator(".card").filter({
    has: page.getByRole("heading", { name: "The estimates compared" }),
  });
  await expect(compare.locator("tbody tr")).toHaveCount(5);
  // The daily estimates are summed into the same dekad.
  for (const name of ["ARC 2.0", "RFE 2.0", "GPM IMERG"])
    await expect(
      compare.locator("tbody tr").filter({ hasText: name }),
    ).toContainText("%");
  await estimate.selectOption({ label: "GPM IMERG" });
  await expect(page).toHaveURL(/source=imerg/);
  await expect(
    page.getByText(/IMERG Late Run daily totals/).first(),
  ).toBeVisible();
  await expect(
    page.locator("tbody tr").filter({ hasText: "Kenya" }).first(),
  ).toBeVisible();
  await page.setViewportSize({ width: 390, height: 844 });
  await noHorizontalScroll(page);
});

test("past weeks are forecast and verified, and the correlation map appears", async ({
  page,
}) => {
  test.setTimeout(300_000);
  await page.goto("/maps/correlation");
  await expect(
    page.getByText(
      /needs at least 3 verified forecasts of the model in use; 0 are verified/,
    ),
  ).toBeVisible();
  await page
    .getByRole("button", { name: "Forecast and verify past weeks" })
    .click();
  // The local mirror holds the four previous weekly runs and the CHIRPS days of their
  // weeks; once they are verified the map replaces the note.
  await expect(
    page.getByRole("img", { name: /over verified forecasts/ }),
  ).toBeVisible({ timeout: 280_000 });
  // The map says how noisy a correlation over so few weeks is.
  await expect(
    page.getByText(/only r above 0\.\d{2,3} differs from chance/),
  ).toBeVisible();
  await page.goto("/verification");
  await expect(
    page.getByRole("heading", { name: "How to read the scores" }),
  ).toBeVisible();
  const stat = page.locator(".stat").filter({ hasText: "Verified forecasts" });
  await expect(stat.locator(".value")).toHaveText("4");
  await expect(
    page.getByRole("link", { name: "Model performance since June" }),
  ).toBeVisible();
  // The regional mean with the scores' 95% intervals, and the ensemble's reliability
  // diagram and ROC curve from the members' probabilities, each folded away.
  const means = await unfold(page, /Regional mean and scores/);
  await expect(
    means.getByRole("img", { name: /Regional mean Week-2 rainfall/ }),
  ).toBeVisible();
  // The past weeks here hold raw ECMWF and MBC (their runs have no upper-air fields).
  await expect(
    means.locator("tbody tr").filter({ hasText: "MBC" }).first(),
  ).toContainText(" to ");
  const roc = await unfold(page, /Reliability and ROC/);
  await expect(
    roc.locator(".stat").filter({ hasText: "Weeks" }).locator(".value"),
  ).toHaveText("4");
  // The best layer the weeks hold is shown first.
  await expect(roc.getByLabel("Forecast layer")).toHaveValue("mbc");
  await expect(
    roc.getByRole("img", { name: /Reliability diagram/ }),
  ).toBeVisible();
  await expect(roc.getByRole("img", { name: /ROC curve/ })).toBeVisible();
  // The Brier score, a single number, is shown in its three parts.
  await expect(
    roc.getByRole("img", { name: /Brier score in three parts/ }),
  ).toBeVisible();
  if (process.env.SCREENSHOTS) {
    await means.screenshot({ path: `${process.env.SCREENSHOTS}/means.png` });
    await roc.screenshot({ path: `${process.env.SCREENSHOTS}/roc.png` });
  }
  // The latest verified week is also scored against ARC 2.0, RFE 2.0 and GPM IMERG.
  const latest = await unfold(page, /Latest week by observation/);
  const others = latest.locator("tbody tr");
  await expect(others.filter({ hasText: "CHIRPS (reference)" })).toBeVisible();
  for (const name of ["ARC 2.0", "RFE 2.0", "GPM IMERG"])
    await expect(others.filter({ hasText: name }).first()).toContainText(" mm");
  // This week's forecast is still the current one.
  await page.goto("/forecasts");
  await expect(
    page.getByRole("heading", { name: "What fell that week" }),
  ).toBeVisible();
  // It says when its comparison with the observed rainfall comes, and links to the
  // newest verified week's.
  const pending = page.locator("section.card").filter({
    has: page.getByRole("heading", { name: "What fell that week" }),
  });
  await expect(pending).toContainText(
    "appears here once CHIRPS covers the week",
  );
  await expect(
    pending.getByRole("link", { name: /See the newest verified week/ }),
  ).toBeVisible();
  // The archive lists the weekly forecasts (Sunday runs) with the latest marked, and a
  // verified week shows its forecast beside what CHIRPS and the other estimates observed.
  await page.goto("/forecasts/archive");
  const weeks = page
    .locator("section.card")
    .filter({ has: page.getByRole("heading", { name: /Weekly forecasts/ }) });
  await expect(weeks.locator("tbody tr").first()).toContainText("Latest");
  await expect(weeks.locator("tbody tr").first()).toContainText("03:00 EAT");
  await weeks
    .locator("tbody tr")
    .filter({ hasText: "Verified · CHIRPS" })
    .first()
    .getByRole("link", { name: "Forecast vs observed →" })
    .click();
  await expect(page).toHaveURL(/#observed$/);
  const observed = page.locator("section.card").filter({
    has: page.getByRole("heading", { name: "What fell that week" }),
  });
  await expect(
    observed.getByRole("img", { name: /Rainfall observed by CHIRPS/ }),
  ).toBeVisible({ timeout: 60_000 });
  // Each map's caption on a line below what it shows: the forecast's mean and scores, then
  // what was observed, the wettest country and how far that was from the forecast.
  const metrics = observed.locator(".caption-metrics");
  await expect(metrics).toHaveCount(2);
  await expect(metrics.first()).toHaveText(
    /^Mean [\d.]+ mm · off by [\d.]+ mm on average \(MAE\) · RMSE [\d.]+ mm( · correlation -?[\d.]+)?$/,
  );
  await expect(metrics.last()).toHaveText(
    /^Mean [\d.]+ mm( · wettest [A-Za-z ]+ \([\d.]+ mm\))? · ([\d.]+ mm (less|more) than forecast|as much as forecast)$/,
  );
  await expect(observed.getByText(/\(against /)).toHaveCount(0);
  // Under the maps: the week's means and scores, and its chance of a wet week.
  await expect(
    observed.getByRole("columnheader", { name: "Observed mean" }),
  ).toBeVisible();
  // The week's chance of a wet week sits in a closed section for forecasters.
  const chances = await unfold(page, /For forecasters: chance of a wet week/);
  await expect(
    chances.getByRole("img", { name: /Reliability diagram/ }),
  ).toBeVisible();
  await expect(chances.getByRole("img", { name: /ROC curve/ })).toBeVisible();
  if (process.env.SCREENSHOTS)
    await observed.screenshot({
      path: `${process.env.SCREENSHOTS}/observed.png`,
    });
  await observed
    .getByRole("combobox", { name: "Observed rainfall" })
    .selectOption({ label: "ARC 2.0" });
  await expect(
    observed.getByRole("img", { name: /Rainfall observed by ARC 2\.0/ }),
  ).toBeVisible({ timeout: 60_000 });
  await expect(
    observed.locator("tbody tr").filter({ hasText: "GPM IMERG" }),
  ).toContainText(/\d/);
});

test("the About page says what the service is for", async ({ page }) => {
  await page.goto("/");
  await page
    .getByRole("contentinfo")
    .getByRole("link", { name: "About this service" })
    .click();
  await expect(
    page.getByRole("heading", { name: "About this service", level: 1 }),
  ).toBeVisible();
  await expect(page.getByText(/7 to 14 days/)).toBeVisible();
  await expect(page.locator("main")).not.toContainText(/internship/i);
});

test("no page shows code, identifiers or checksums", async ({ page }) => {
  // This crawl opens 27 pages, including the first full-grid verification maps.
  test.setTimeout(240_000);
  const code =
    /w2-\d{4}-\d{2}-\d{2}-[0-9a-f]{8}|[a-z0-9]+_[a-z0-9_]+_v\d|\.ya?ml\b|python -m|sha-?256|\b[0-9a-f]{20,}\b|\{"|week2_steps|max\(|\bHybrid7\b|-candidate\.\d|\bby startup\b|\.(nc|tif|json|py)\b|\b[A-Z][A-Z0-9]*_[A-Z0-9_]{2,}\b/;
  for (const path of [
    "/",
    "/forecasts",
    "/forecasts/hybrid",
    "/forecasts/archive",
    "/countries",
    "/countries/kenya",
    "/maps/rainfall",
    "/maps/correlation",
    "/maps/bias",
    "/monitoring",
    "/monitoring?source=tamsat",
    "/monitoring?source=arc2",
    "/verification",
    "/verification/experimental",
    "/bulletin",
    "/bulletins",
    "/models",
    "/data",
    "/data/ecmwf",
    "/data/chirps",
    "/data/tamsat",
    "/data/arc2",
    "/data/rfe2",
    "/data/imerg",
    "/data/runs",
    "/system",
    "/copilot",
  ]) {
    await page.goto(path);
    await expect(page.getByRole("heading", { level: 1 })).toBeVisible();
    // Verification pages calculate maps from several full grids before rendering.
    await expect(page.locator(".skeleton"), path).toHaveCount(0, {
      timeout: 60_000,
    });
    const text = await page.locator("body").innerText();
    expect(text.match(code)?.[0] ?? "", path).toBe("");
  }
});

test("the latest forecast shows its layers, maps and countries", async ({
  page,
}) => {
  await page.goto("/forecasts");
  await expect(page.getByRole("heading", { level: 1 })).toContainText(
    "Weekly Forecast for",
  );
  await expect(page.getByText("ECMWF ensemble + MBC").first()).toBeVisible();
  const products = await unfold(page, "How this forecast was made");
  await expect(products.getByText("Available", { exact: true })).toHaveCount(2);
  await expect(products.getByText("In progress", { exact: true })).toHaveCount(
    1,
  );
  // One map, with its layers; the bulletin map is a download, not a second map.
  await expect(
    page.getByRole("group", { name: "Map layer" }).first(),
  ).toBeVisible();
  const files = await unfold(page, "Downloads");
  await expect(files.getByText("Map: MBC")).toBeVisible();
  await expect(
    page.locator("tbody tr").filter({ hasText: "Kenya" }).first(),
  ).toBeVisible();
  // Not verified yet: the page says when the observed rainfall comes.
  await expect(
    page.getByRole("heading", { name: "What fell that week" }),
  ).toBeVisible();
});

test("the hybrid layer says what it still needs", async ({ page }) => {
  await page.goto("/forecasts/hybrid");
  await expect(page.getByText("In progress").first()).toBeVisible();
  await expect(
    page.getByRole("heading", { name: "What is needed to complete it" }),
  ).toBeVisible();
  await expect(
    page.getByText(/upper-air \(pressure-level\)/).first(),
  ).toBeVisible();
});

test("a country page has its own map and figures", async ({ page }) => {
  await page.goto("/countries/kenya");
  await expect(
    page.getByRole("heading", { level: 1, name: "Kenya" }),
  ).toBeVisible();
  await expect(page.getByText("Area mean", { exact: true })).toBeVisible();
  await mapLoaded(page, /Kenya/);
});

test("data sources: every source is fetched and has its page", async ({
  page,
}) => {
  await page.goto("/data/ecmwf");
  await expect(
    page.getByRole("heading", { name: "Downloaded runs" }),
  ).toBeVisible();
  const downloaded = page
    .locator("section.card")
    .filter({ has: page.getByRole("heading", { name: "Downloaded runs" }) })
    .locator("tbody tr")
    .first();
  await expect(downloaded).toContainText("03:00 EAT");
  await expect(downloaded).toContainText("Local copy");
  await page.goto("/data/tamsat");
  await expect(
    page.getByRole("heading", { name: "Downloaded dekads" }),
  ).toBeVisible();
  await expect(page.locator("tbody tr")).toHaveCount(1);
  for (const [path, title] of [
    ["/data/arc2", "ARC 2.0"],
    ["/data/rfe2", "RFE 2.0"],
    ["/data/imerg", "GPM IMERG Late Run"],
  ]) {
    await page.goto(path);
    await expect(
      page.getByRole("heading", { level: 1, name: title }),
    ).toBeVisible();
    await expect(page.locator("tbody tr")).toHaveCount(1);
  }
  await page.goto("/data");
  await expect(page.getByText("Coming later")).toHaveCount(0);
});

test("system status reports the downloaded input and the issued forecast", async ({
  page,
}) => {
  await page.goto("/system");
  const row = (name: string) =>
    page
      .locator(".health-row")
      .filter({ has: page.getByText(name, { exact: true }) });
  await expect(row("ECMWF input")).toContainText("Healthy");
  await expect(row("Operational forecasts")).toContainText("Healthy");
  await expect(row("MBC + AI/ML forecast")).toContainText("In progress");
  await expect(row("CHIRPS monitoring")).toContainText("Healthy");
  await expect(row("TAMSAT monitoring")).toContainText("Healthy");
  await expect(row("ARC 2.0 monitoring")).toContainText("Healthy");
  await expect(row("RFE 2.0 monitoring")).toContainText("Healthy");
  await expect(row("GPM IMERG monitoring")).toContainText("Healthy");
  await expect(row("Bulletin email")).toContainText("Healthy");
});

test("the weekly bulletin shows how last week went, not the correction", async ({
  page,
}) => {
  await page.goto("/bulletin");
  await expect(
    page.getByRole("heading", { name: "How Last Week's Forecast Did" }),
  ).toBeVisible();
  await expect(
    page.getByRole("heading", {
      name: "Why This Forecast Differs from the ECMWF Model",
    }),
  ).toHaveCount(0);
  // The past weeks verified above: the bulletin says how the latest of them was forecast.
  await expect(
    page.getByRole("heading", {
      name: "How Last Week's Forecast Did",
      exact: true,
    }),
  ).toBeVisible();
  await expect(page.getByText(/RMSE \d+\.\d mm, mean error/)).toBeVisible();
});

test("a reference the Copilot cites opens as a readable page", async ({
  page,
}) => {
  await page.goto("/references?id=verification-guide");
  await expect(
    page.getByRole("heading", { name: "Verification guide", level: 1 }),
  ).toBeVisible();
  await expect(page.getByText(/RMSE and MAE summarize/)).toBeVisible();
});

test("a link to a forecast no longer held says so and opens the latest", async ({
  page,
}) => {
  await page.goto("/forecasts?id=w2-2026-01-04-0000abcd");
  await expect(page.getByText("This forecast is no longer held")).toBeVisible();
  await page.getByRole("link", { name: "Open the latest forecast" }).click();
  await expect(page).toHaveURL(/\/forecasts$/);
  await expect(page.getByText("This forecast is no longer held")).toHaveCount(
    0,
  );
});

test("the climatology tab shows the normal for the week and each country against it", async ({
  page,
}) => {
  await page.goto("/forecasts");
  await page
    .locator(".product-bar")
    .getByRole("link", { name: "Climatology" })
    .click();
  await expect(page).toHaveURL(/\/forecasts\/climatology/);
  await expect(
    page.getByRole("heading", { name: "Climatology", level: 1 }),
  ).toBeVisible();
  const table = page.locator(".card").filter({
    has: page.getByRole("heading", { name: "Each country against normal" }),
  });
  await expect(table.locator("tbody tr")).toHaveCount(11);
  const map = page.getByRole("combobox", { name: "Map" });
  await expect(
    page.getByRole("img", { name: /normal rainfall for/ }),
  ).toBeVisible();
  await map.selectOption({ label: "Forecast compared with normal" });
  await expect(
    page.getByRole("img", { name: /below, near or above normal/ }),
  ).toBeVisible();
});

test("the rainfall maps carry one line for the area chosen", async ({
  page,
}) => {
  await page.goto("/maps/rainfall");
  await expect(page.locator(".maps-line")).toContainText("Over Eastern Africa");
  await page.getByLabel("Area").selectOption("Kenya");
  await expect(page.locator(".maps-line")).toContainText("Over Kenya");
});
