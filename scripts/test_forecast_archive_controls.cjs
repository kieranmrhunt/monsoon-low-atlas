// Exercise the published forecast script with explicit planned gaps and old sidecars.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');
const repo = path.resolve(__dirname, '..');
const html = fs.readFileSync(path.join(repo, 'index.html'), 'utf8');
const asset = html.match(/src="(assets\/forecast-app\.[a-f0-9]+\.js)"/)[1];
const source = fs.readFileSync(path.join(repo, asset), 'utf8').replace(
  'let reanalysisManifestPromise = null;',
  `globalThis.qa = {state, archiveStarts, archiveAvailability, archiveCycleGroups,
    startSummary, filteredArchive, renderArchiveFilters, ensembleStatus}; return;
    let reanalysisManifestPromise = null;`
);
const elements = {};
const elem = selector => elements[selector] ||= {value: ''};
const root = {querySelector: elem};
const context = {
  document: {getElementById: id => id === 'mla-data-config' ? {textContent: '{}'} : root},
  localStorage: {getItem: () => '{"verificationModels":[]}'}
};
vm.runInNewContext(source, context);
const q = context.qa;
const {state} = q;
assert.equal(state.hasVerificationModelPreference, false, 'An empty saved list must load the initial verification models');
const deterministic = {id: 'aigfs', label: 'AIGFS', kind: 'deterministic'};
const ensemble = {id: 'aigefs', label: 'AIGEFS', kind: 'ensemble'};
function run(model, hour) {
  const time = `2026-12-13T${hour}:00:00Z`;
  return {model, cycle: '20261213' + hour, cycle_utc: time, valid_start_utc: time,
    valid_end_utc: '2026-12-15T18:00:00Z', search_text: model + ' cyclone'};
}
state.manifest = {
  models: [deterministic, ensemble],
  archive: [run('aigfs', '18'), run('aigefs', '18'), run('aigefs', '12')],
  tigge_archive: [run('aigefs', '12')],
  planned_backfill_cycles: ['tigge-dwd:2026060100', 'tigge-dwd:2026060112', 'tigge-dwd:2026060112'],
  missing_cycles: [
    'tigge-dwd:2026060100',
    'aigfs:2026121312', 'aigfs:2026121312', 'aigefs:2026121312',
    'aigefs:2026023100', 'malformed', 'aigfs:2026121427'
  ]
};
state.archiveDate = '2026-12-13';
state.archiveHour = '18';
state.archiveModels.add('invalid');
assert.equal(q.archiveStarts().gaps.get('aigfs'), 1);
assert.equal(q.archiveStarts().gaps.has('aigefs'), false);
assert.equal(state.archiveModels.size, 0);
assert.equal(q.startSummary('2026-06-01').pending, 2);
assert.equal(q.startSummary('2026-06-01').gaps, 0, 'Backfill is separate from outages');
assert.match(q.startSummary('2026-06-01').label, /TIGGE starts awaiting backfill/);
assert.equal(q.startSummary('2026-12-13').count, 3);
assert.match(q.startSummary('2026-12-13').label, /Missing AIGFS 12 UTC/);
assert.equal(q.startSummary('2026-12-14').count, 0);
assert.equal(q.startSummary('2026-12-14').gaps, 0, 'Never infer an expected start from valid coverage');
assert.equal(q.archiveAvailability().get('2026-12-14').get('06').runs, 3);
const valid = q.filteredArchive();
assert.equal(valid.length, 3);
assert.equal(q.archiveCycleGroups(valid)[0].models.size, 2);
assert.equal(q.archiveCycleGroups(valid)[1].models.size, 1);
state.archiveModels.add('aigefs');
assert.equal(q.startSummary(state.archiveDate).gaps, 0);
assert.equal(q.startSummary('2026-06-01').pending, 0, 'AIGEFS filter excludes the TIGGE queue');
assert.equal(q.filteredArchive().length, 2);
state.archiveModels.add('aigfs');
state.archiveCycle = '2026121318';
assert.equal(q.renderArchiveFilters(valid).length, 2);
assert.equal(elem('#mlaForecastArchiveCompare').textContent, 'Load 2 runs');
assert.match(elem('#mlaForecastArchiveCycle').innerHTML, /All models in view/);
assert.match(elem('#mlaForecastArchiveCycle').innerHTML, /Some models in view/);
state.archiveCycle = '2026121312';
assert.equal(q.filteredArchive().length, 1);
assert.equal(q.renderArchiveFilters(valid)[0].model, 'aigefs');
assert.match(elem('#mlaForecastArchiveFilterStatus').textContent, /No matching run for AIGFS/);
state.archiveCycle = '2026121306';
assert.equal(q.renderArchiveFilters(valid).length, 0);
assert.equal(elem('#mlaForecastArchiveCompare').disabled, true);
state.archiveCycle = '';
elem('#mlaForecastArchiveSearch').value = 'nonsense';
assert.equal(q.filteredArchive().length, 0);
assert.equal(q.ensembleStatus(deterministic, {members_expected: 1, members_available: 1}), null);
assert.equal(q.ensembleStatus(ensemble, {}).count, '?');
const partial = q.ensembleStatus(ensemble, {}, {members: {available: 30, expected: 31}});
assert.equal(partial.partial, true);
assert.match(partial.label, /30\/31/);
assert.equal(q.ensembleStatus(ensemble, {members_available: 31, members_expected: 31}).partial, false);
state.archiveStarts = null;
delete state.manifest.missing_cycles;
assert.equal(q.startSummary(state.archiveDate).gaps, 0, 'Older archives have no confirmed missing runs');
console.log('Forecast archive filters, initialisations, coverage and ensemble checks passed.');
