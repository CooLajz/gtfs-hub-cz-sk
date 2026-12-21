import test from "node:test";
import assert from "node:assert/strict";
import { restoreFilters, stopReference } from "../web/src/stops.js";

const stop = {
  id: "U15118N1866", stop_key: "sk_group", lines: ["501"], directions: ["Brno"],
  platforms: [{ id: "Z1", stop_key: "sk_platform" }],
};

test("Board links preserve group, platform, line and direction through renumbering", async () => {
  assert.equal(stopReference(stop), "sk_group");
  assert.equal(stopReference({ stop_id: "old", stop_key: "sk_platform" }), "sk_platform");
  const params = new URLSearchParams("platform=old&line=501&direction=Brno");
  const restored = await restoreFilters(stop, params, async path => {
    assert.equal(path, "stops/old");
    return stop.platforms[0];
  });
  assert.deepEqual(restored, { platform: "sk_platform", line: "501", direction: "Brno" });
  assert.deepEqual(await restoreFilters(stop, new URLSearchParams(restored), assert.fail), restored);
});

test("Reused IDs, foreign platforms and missing filters never expand a board silently", async () => {
  const params = new URLSearchParams("platform=Z1");
  await assert.rejects(restoreFilters(stop, params, async () => { throw Error("reused"); }), /reused/);
  await assert.rejects(restoreFilters(stop, params, async () => ({ stop_key: "other" })), /nepatří/);
  await assert.rejects(restoreFilters(stop, new URLSearchParams("line=999")), /linka/);
  await assert.rejects(restoreFilters(stop, new URLSearchParams("direction=Praha")), /směr/);
  assert.equal(stopReference({ id: "legacy" }), "legacy");
});
