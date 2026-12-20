// Offline, opt-in: use the same Renovate installation as the strict validator.
import assert from 'node:assert/strict';
import { readFile } from 'node:fs/promises';
import path from 'node:path';
import { test } from 'node:test';
import { pathToFileURL } from 'node:url';

const root = process.env.RENOVATE_PACKAGE_DIR;
if (!root) throw new Error('Set RENOVATE_PACKAGE_DIR to the installed renovate package');
const load = name => import(pathToFileURL(path.resolve(root, 'dist', name)));
const { resolveConfigPresets } = await load('config/presets/index.js');
const { applyPackageRules } = await load('util/package-rules/index.js');
const { get: versioning } = await load('modules/versioning/index.js');
const { isScheduledNow } = await load('workers/repository/update/branch/schedule.js');
const { config } = await resolveConfigPresets(JSON.parse(await readFile('renovate.json', 'utf8')));
const dep = (name, updateType = 'patch') => applyPackageRules({
  ...config, manager: 'gradle', datasource: 'maven', depName: name, packageName: name, updateType,
  packageFile: 'gradle/libs.versions.toml', versioning: 'gradle',
});
const newpipe = await dep('com.github.TeamNewPipe:NewPipeExtractor');

test('JitPack aliases, snapshot/RC and invalid coordinates cannot replace stable v-tags', () => {
  const rule = versioning(newpipe.versioning);
  assert.deepEqual(newpipe.registryUrls, ['https://jitpack.io']);
  assert.deepEqual(['0.27.2', 'v0.27.2', 'v0.27.3-rc1', 'v0.28.0-SNAPSHOT', 'HEAD', ''].filter(v => rule.isVersion(v)), ['v0.27.2']);
  assert.ok(rule.isGreaterThan('v0.27.10', 'v0.27.2'));
});

test('NewPipe is eligible on Tuesday; other dependencies keep the Monday window', async () => {
  const media = await dep('androidx.media3:media3-exoplayer');
  const now = Date.now;
  try {
    Date.now = () => Date.parse('2026-12-22T02:00:00Z');
    assert.ok(isScheduledNow(newpipe));
    assert.equal(isScheduledNow(media), false);
    Date.now = () => Date.parse('2026-12-21T02:00:00Z');
    assert.ok(isScheduledNow(media));
  } finally { Date.now = now; }
});

test('group only compatible test patches; retain manual production and wrapper review', async () => {
  for (const name of ['org.junit.jupiter:junit-jupiter-api', 'org.junit.platform:junit-platform-launcher', 'io.mockk:mockk']) {
    assert.equal((await dep(name)).groupName, 'Test library patches');
    assert.notEqual((await dep(name, 'major')).groupName, 'Test library patches');
  }
  for (const name of ['androidx.media3:media3-exoplayer', 'com.google.firebase:firebase-bom', 'org.jetbrains.kotlin:kotlin-stdlib', 'com.android.application', 'com.github.TeamNewPipe:NewPipeExtractor']) {
    const review = await dep(name);
    assert.equal(review.automerge, false);
    assert.notEqual(review.groupName, 'Test library patches');
  }
  const wrapper = await applyPackageRules({ ...config, manager: 'gradle-wrapper', datasource: 'gradle-version', depName: 'gradle', packageName: 'gradle', updateType: 'major', packageFile: 'gradle/wrapper/gradle-wrapper.properties' });
  assert.equal(wrapper.automerge, false);
});
