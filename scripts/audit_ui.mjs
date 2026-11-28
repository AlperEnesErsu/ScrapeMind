/**
 * Accessibility and reflow audit over the pages scripts/render_pages.py wrote.
 *
 *   node scripts/audit_ui.mjs <directory>
 *
 * Two checks, both of which caught real defects when they were first run by
 * hand: axe-core at WCAG 2.2 A/AA, and horizontal overflow at the three widths
 * WCAG 1.4.10 cares about. Every page in this app overflowed at 320px until a
 * missing `min-width: 0` was found, and six pages carried controls a screen
 * reader announced with no name at all.
 *
 * This lives in the repo rather than calling a sibling toolkit so CI can run
 * it. It needs playwright and axe-core; the CI job installs both.
 */

import { readdirSync, readFileSync } from "node:fs";
import { pathToFileURL } from "node:url";
import path from "node:path";
import { chromium } from "playwright";
import { createRequire } from "node:module";

const require = createRequire(import.meta.url);
const AXE_SOURCE = readFileSync(require.resolve("axe-core/axe.min.js"), "utf8");

const WIDTHS = [280, 320, 414];

/**
 * The one violation this UI claims knowingly. The activity heatmap draws a
 * year as 10px cells; 24px targets would make a year view impossible, and
 * WCAG 2.2 allows an equivalent control instead — the date input beside it
 * drives the same filter and is keyboard reachable. See docs/DESIGN.md.
 *
 * Scoped as tightly as it can be: this rule, on these elements, on this page.
 * Anything else reporting target-size is a real finding.
 */
const KNOWN_EXCEPTIONS = [
  {
    page: "library",
    ruleId: "target-size",
    selectorPattern: /heatmap-day|data-date=/,
    why: "heatmap cells; equivalent date input provided (docs/DESIGN.md)",
  },
];

function isKnown(page, ruleId, nodes) {
  return KNOWN_EXCEPTIONS.some(
    (e) =>
      e.page === page &&
      e.ruleId === ruleId &&
      nodes.every((n) => e.selectorPattern.test(String(n.target)))
  );
}

async function auditPage(browser, file) {
  const name = path.basename(file, ".html");
  const url = pathToFileURL(file).href;
  const findings = [];

  // Reduced motion, so no scroll is ever animated. Chat mode autofocuses its
  // textarea, so the page scrolls on load and again on every resize below,
  // and Bootstrap's `scroll-behavior: smooth` (on only under
  // `prefers-reduced-motion: no-preference`) turns each into an animation
  // axe can land in the middle of. Part-way through, the first sidebar link
  // sits mostly under the sticky topbar and reads as a target-size failure;
  // at rest it does not. Which one CI saw depended on timing, so the audit
  // failed on some runs and on varying pages. Overriding `scroll-behavior`
  // from an init script did not stop it. The only other rule reduced motion
  // changes is hiding `.splash`, which no audited page renders.
  const page = await browser.newPage({ reducedMotion: "reduce" });
  await page.goto(url, { waitUntil: "load" });
  // The citation graph draws after load: it fetches vis-network, then its
  // data. Auditing at "load" would measure the spinner, not the graph users
  // see. Bounded, and a load that fails still ends the wait (the page shows
  // its empty overlay instead), so this never hangs the audit.
  await page
    .waitForFunction(
      () => {
        const spinner = document.getElementById("cg-spinner");
        return !spinner || spinner.classList.contains("d-none");
      },
      null,
      { timeout: 20000 }
    )
    .catch(() => console.log(`  ~ ${name}: citation graph still loading after 20s; audited as is`));

  // Accessibility, at the desktop width the app is mostly used at.
  await page.setViewportSize({ width: 1280, height: 900 });
  // ...and from the top of the page, as every other page is measured, once
  // the scroll position has held still for two frames. The autofocused
  // element is blurred first: while it has focus the browser scrolls it back
  // into view after the jump to the top, by an amount that again varies.
  await page.evaluate(async () => {
    document.activeElement?.blur();
    window.scrollTo(0, 0);
    const frame = () => new Promise((r) => requestAnimationFrame(r));
    for (let still = 0, last = -1, n = 0; still < 2 && n < 60; n++) {
      await frame();
      still = window.scrollY === last ? still + 1 : 0;
      last = window.scrollY;
    }
  });
  await page.evaluate(AXE_SOURCE);
  const results = await page.evaluate(async () =>
    // eslint-disable-next-line no-undef
    await axe.run(document, { runOnly: { type: "tag", values: ["wcag2a", "wcag2aa", "wcag22aa"] } })
  );

  for (const v of results.violations) {
    if (isKnown(name, v.id, v.nodes)) {
      console.log(`  ~ ${name}: ${v.id} (${v.nodes.length}) — known exception, allowed`);
      continue;
    }
    findings.push(
      `${name}: ${v.impact ?? "unknown"} ${v.id} — ${v.help} (${v.nodes.length} node(s))\n` +
        v.nodes
          .slice(0, 3)
          .map((n) => `      ${n.target}`)
          .join("\n")
    );
  }

  // Reflow. A page that scrolls sideways on a phone fails WCAG 1.4.10.
  for (const width of WIDTHS) {
    await page.setViewportSize({ width, height: 900 });
    const overflow = await page.evaluate(() => {
      const doc = document.documentElement;
      return doc.scrollWidth - doc.clientWidth;
    });
    if (overflow > 1) {
      // A hint only -- pass/fail is decided above. It names the element whose
      // *visible* right edge reaches furthest past the viewport, which is not
      // the same as the furthest bounding box: KaTeX's MathML copy and every
      // .visually-hidden span are clipped to nothing yet keep a full-width
      // box, and the old hint named them while the real culprit went unnamed.
      const widest = await page.evaluate((vw) => {
        const visibleRight = (el) => {
          let right = el.getBoundingClientRect().right;
          for (let a = el; a && a !== document.documentElement; a = a.parentElement) {
            const cs = getComputedStyle(a);
            // Clipped away entirely (sr-only, .katex-mathml) or by a shape:
            // nothing of it can be what the user scrolls sideways to see.
            if (cs.clip !== "auto" && cs.clip !== "" && /absolute|fixed/.test(cs.position)) return null;
            if (cs.clipPath && cs.clipPath !== "none") return null;
            // An ancestor that clips or scrolls its overflow contains it; only
            // the part inside that ancestor can reach the page's edge.
            if (a !== el && a !== document.body && cs.overflowX !== "visible") {
              right = Math.min(right, a.getBoundingClientRect().right);
            }
          }
          return right;
        };
        let worst = null;
        for (const el of document.querySelectorAll("body *")) {
          const r = el.getBoundingClientRect();
          if (r.right <= vw + 1 || (r.width === 0 && r.height === 0)) continue;
          const right = visibleRight(el);
          if (right !== null && right > vw + 1 && (!worst || right > worst.right)) {
            worst = { right, tag: el.tagName.toLowerCase(), cls: String(el.className).slice(0, 40) };
          }
        }
        return worst;
      }, width);
      findings.push(
        `${name}: horizontal overflow of ${overflow}px at ${width}px` +
          (widest ? ` (widest: ${widest.tag}.${widest.cls})` : "")
      );
    }
  }

  await page.close();
  return findings;
}

async function main() {
  const dir = process.argv[2];
  if (!dir) {
    console.error("usage: node scripts/audit_ui.mjs <directory-of-rendered-pages>");
    return 2;
  }

  const files = readdirSync(dir)
    .filter((f) => f.endsWith(".html"))
    .map((f) => path.resolve(dir, f));

  if (files.length === 0) {
    console.error(`no .html files in ${dir} — did render_pages.py run?`);
    return 2;
  }

  const browser = await chromium.launch();
  const all = [];
  for (const file of files) {
    all.push(...(await auditPage(browser, file)));
  }
  await browser.close();

  console.log("");
  if (all.length > 0) {
    console.log(`FAIL — ${all.length} finding(s) across ${files.length} page(s):\n`);
    for (const f of all) console.log(`  x ${f}`);
    console.log("");
    console.log("docs/DESIGN.md explains the rules and the one allowed exception.");
    return 1;
  }

  console.log(`OK — ${files.length} page(s): no WCAG 2.2 A/AA violations, no reflow at 280/320/414px.`);
  return 0;
}

process.exit(await main());
