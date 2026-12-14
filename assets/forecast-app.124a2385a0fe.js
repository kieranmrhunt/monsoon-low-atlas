(function () {
	'use strict';

	const root = document.getElementById('monsoon-low-atlas');
	const panel = document.getElementById('mlaPanelForecast');
	if (!root || !panel) return;
	const $ = selector => root.querySelector(selector);
	const config = JSON.parse(document.getElementById('mla-data-config').textContent || '{}');
	const DOMAIN = {west: 45, east: 120, south: -15, north: 45};
	const HOUR_MS = 3600000;
	const DEFAULT_MAP = {zoom: 1.45, longitude: 82, latitude: 20};
	const DEFAULT_ARCHIVE_DATE = '2016-07-01';
	const PREFERENCES_KEY = 'monsoon-low-atlas.forecast.v2';
	const MODEL_TRACK_COLOURS = {
		gfs: '#d43b20', gefs: '#ff1e78', 'gefs-extended': '#a45b00', ifs: '#0057b8', 'ifs-ens': '#a55a69',
		aigfs: '#699600', aigefs: '#6969a5',
		weathernext2: '#00694b',
		'graphcast-noaa': '#008d9e', 'graphcast-ifs-noaa': '#754319',
		aifs: '#d200ff', 'aifs-ens': '#782d78', 'ukmo-global': '#58636d', 'mogreps-g': '#961e00',
		'gefs-control': '#a578c3', 'tigge-ecmwf': '#008b45',
		'tigge-bom': '#0087d2', 'tigge-cma': '#c3784b', 'tigge-cptec': '#6978ff',
		'tigge-dwd': '#c369a5', 'tigge-eccc': '#ff0fc3', 'tigge-imd': '#c21d9b',
		'tigge-jma': '#964bff', 'tigge-kma': '#005a78', 'tigge-mf': '#4b5a00',
		'tigge-ncep': '#7133bd', 'tigge-ncmrwf': '#a77900', 'tigge-ukmo': '#960f3c'
	};
	const ANALYSIS_TRACKS = Object.freeze({
		era5: {label: 'ERA5', colour: '#000000', detail: 'all active systems'},
		merra2: {label: 'MERRA-2', colour: '#c51b7d', detail: 'all active systems'},
		imdaa: {label: 'IMDAA', colour: '#008c95', detail: 'all active systems'},
		jra55: {label: 'JRA-55', colour: '#e66101', detail: 'all active systems'},
		erainterim: {label: 'ERA-Interim', colour: '#5e3c99', detail: 'all active systems'}
	});
	const ALTERNATIVE_ANALYSIS_KEYS = Object.freeze(Object.keys(ANALYSIS_TRACKS).filter(source => source !== 'era5'));
	const OPERATIONAL_MODEL_ORDER = [
		'gfs', 'gefs', 'gefs-extended', 'ifs', 'ifs-ens', 'aifs', 'aifs-ens', 'aigfs', 'aigefs',
		'weathernext2', 'graphcast-noaa', 'graphcast-ifs-noaa', 'mogreps-g'
	];
	let storedPreferences = {};
	try {
		storedPreferences = JSON.parse(localStorage.getItem(PREFERENCES_KEY) || '{}');
		if (!storedPreferences || typeof storedPreferences !== 'object') storedPreferences = {};
	} catch (_) {
		storedPreferences = {};
	}
	const storedModels = Array.isArray(storedPreferences.selectedModels)
		? storedPreferences.selectedModels.filter(value => typeof value === 'string')
		: null;
	const storedAnalyses = Array.isArray(storedPreferences.analysisSources)
		? storedPreferences.analysisSources.filter(value => Object.hasOwn(ANALYSIS_TRACKS, value))
		: storedPreferences.showEra5 === false ? [] : ['era5'];
	const storedVerificationModels = Array.isArray(storedPreferences.verificationModels) && storedPreferences.verificationModels.length > 0
		? storedPreferences.verificationModels.filter(value => typeof value === 'string')
		: null;
	const state = {
		mode: storedPreferences.mode === 'archive' ? 'archive' : 'latest', manifest: null, payload: null, geo: null, boundary: null,
		selectedModels: new Set(storedModels || []), hasModelPreference: storedModels !== null, latestPayloads: new Map(), modelLoads: new Map(),
		fullPayloads: new Map(), fullLoads: new Map(), fullFailures: new Set(), archiveEntriesCache: null,
		archiveColourIndexes: new Map(), archiveManifestLoaded: false, archiveManifestLoad: null,
		systemGroupsCache: null, systemGroupsCacheKey: '',
		selectedSystem: null, selectedGroupKeys: new Set(), hoveredSystemKey: '', isolateSystem: false, initialization: typeof storedPreferences.initialization === 'string' ? storedPreferences.initialization : 'latest',
		archiveDate: /^\d{4}-\d{2}-\d{2}$/.test(storedPreferences.archiveDate || '') ? storedPreferences.archiveDate : DEFAULT_ARCHIVE_DATE,
		archiveHour: ['00', '06', '12', '18'].includes(storedPreferences.archiveHour) ? storedPreferences.archiveHour : '00', archiveMonth: '', archiveEntry: null,
		archiveModels: new Set(), archiveCycle: '', archiveStarts: null,
		archiveSelected: new Set(), archivePayloads: new Map(), archiveLoads: new Map(), archiveTimelineTarget: null,
		leadIndex: 0, timelineTimes: [], weather: 'none', weatherModel: '', showMembers: Boolean(storedPreferences.showMembers), analysisSources: new Set(storedAnalyses),
		mapZoom: DEFAULT_MAP.zoom, mapCenterLon: DEFAULT_MAP.longitude,
		mapCenterLat: DEFAULT_MAP.latitude,
		initialised: false, loading: false, weatherCache: new Map(), loadSerial: 0, atlasContextTrack: null, era5Catalogue: null,
		renderSerial: 0, archiveSearchTimer: 0, archiveAvailability: null,
		requestedArchiveRuns: null, requestedSystem: null, requestedValidTime: null,
		verificationSummary: null, verificationLoad: null,
		verificationView: storedPreferences.verificationView === 'selected' ? 'selected' : 'archive',
		verificationMetric: ['position', 'track', 'genesis', 'lysis', 'category', 'pod', 'far', 'csi'].includes(storedPreferences.verificationMetric) ? storedPreferences.verificationMetric : 'position',
		verificationGeneration: storedPreferences.verificationGeneration === 'all' ? 'all' : 'latest',
		verificationCommon: Boolean(storedPreferences.verificationCommon),
		verificationModels: new Set(storedVerificationModels || []), hasVerificationModelPreference: storedVerificationModels !== null
	};
	const meanTrackCaches = new WeakMap();
	const systemTimelineCaches = new WeakMap();
	const evolutionSeriesCaches = new WeakMap();
	const analysisCentreCaches = new WeakMap();
	const analysisHistoryCaches = new WeakMap();
	let reanalysisManifestPromise = null;
	let reanalysisManifest = null;
	let era5AnalysisSeriesPromise = null;
	const nativeReanalysisAssets = new Map();
	const nativeReanalysisLoads = new Map();

	function persistPreferences() {
		try {
			localStorage.setItem(PREFERENCES_KEY, JSON.stringify({
				mode: state.mode,
				selectedModels: [...state.selectedModels],
				initialization: state.initialization,
				archiveDate: state.archiveDate,
				archiveHour: state.archiveHour,
				showMembers: state.showMembers,
				analysisSources: [...state.analysisSources],
				verificationView: state.verificationView,
				verificationMetric: state.verificationMetric,
				verificationGeneration: state.verificationGeneration,
				verificationCommon: state.verificationCommon,
				verificationModels: state.verificationModels.size ? [...state.verificationModels] : undefined
			}));
		} catch (_) {
			// Browsers with blocked storage still retain the same choices for this page view.
		}
	}

	const FORECAST_URL_PARAMETERS = Object.freeze([
		'fmode', 'fdate', 'fhour', 'fquery', 'famod', 'facycle', 'fruns', 'fanalysis', 'fmodels', 'finit',
		'fsystem', 'fgroup', 'ffocus', 'fmembers', 'fvalid', 'fweather', 'fweather_run', 'fzoom', 'fcentre',
		'fverify', 'fvmetric', 'fvgeneration', 'fvcommon', 'fvmodels'
	]);

	function writeForecastUrl() {
		if (!state.initialised || panel.hidden) return;
		const url = new URL(window.location.href);
		for (const name of FORECAST_URL_PARAMETERS) url.searchParams.delete(name);
		url.searchParams.set('tab', 'forecast');
		url.searchParams.set('fmode', state.mode);
		url.searchParams.set('fmodels', [...state.selectedModels].sort().join(',') || 'none');
		url.searchParams.set('fanalysis', [...state.analysisSources].sort().join(',') || 'none');
		if (state.mode === 'latest') {
			if (state.initialization !== 'latest') url.searchParams.set('finit', state.initialization);
		} else {
			if (state.archiveDate) url.searchParams.set('fdate', state.archiveDate);
			url.searchParams.set('fhour', state.archiveHour);
			const query = $('#mlaForecastArchiveSearch').value.trim();
			if (query) url.searchParams.set('fquery', query);
			if (state.archiveModels.size) url.searchParams.set('famod', [...state.archiveModels].sort().join(','));
			if (state.archiveCycle) url.searchParams.set('facycle', state.archiveCycle);
			const selectedRuns = state.archiveSelected.size ? state.archiveSelected : state.requestedArchiveRuns;
			url.searchParams.set('fruns', selectedRuns && selectedRuns.size ? [...selectedRuns].sort().join(',') : 'none');
		}
		const selectedSystem = state.selectedSystem || state.requestedSystem;
		if (selectedSystem) url.searchParams.set('fsystem', `${selectedSystem.runKey}~${selectedSystem.systemId}`);
		if (state.isolateSystem && state.selectedGroupKeys.size) url.searchParams.set('fgroup', [...state.selectedGroupKeys].sort().map(systemKeyToken).join(','));
		url.searchParams.set('ffocus', state.isolateSystem ? '1' : '0');
		url.searchParams.set('fmembers', state.showMembers ? '1' : '0');
		const valid = currentValidTime();
		if (Number.isFinite(valid)) url.searchParams.set('fvalid', new Date(valid).toISOString().slice(0, 13));
		url.searchParams.set('fweather', state.weather);
		if (state.weatherModel) url.searchParams.set('fweather_run', state.weatherModel);
		if (Math.abs(state.mapZoom - DEFAULT_MAP.zoom) > .01) url.searchParams.set('fzoom', state.mapZoom.toFixed(2));
		if (Math.abs(state.mapCenterLon - DEFAULT_MAP.longitude) > .01 || Math.abs(state.mapCenterLat - DEFAULT_MAP.latitude) > .01) {
			url.searchParams.set('fcentre', `${state.mapCenterLon.toFixed(2)},${state.mapCenterLat.toFixed(2)}`);
		}
		if (state.mode === 'archive') {
			url.searchParams.set('fverify', state.verificationView);
			url.searchParams.set('fvmetric', state.verificationMetric);
			url.searchParams.set('fvgeneration', state.verificationGeneration);
			if (state.verificationCommon) url.searchParams.set('fvcommon', '1');
			if (state.verificationModels.size) url.searchParams.set('fvmodels', [...state.verificationModels].sort().join(','));
		}
		history.replaceState(null, '', url);
	}

	function esc(value) {
		return String(value == null ? '' : value).replace(/[&<>'"]/g, character => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', "'": '&#39;', '"': '&quot;'}[character]));
	}

	function clamp(value, minimum, maximum) {
		return Math.max(minimum, Math.min(maximum, value));
	}

	function joinUrl(base, relative) {
		return `${String(base || '').replace(/\/$/, '')}/${String(relative || '').replace(/^\//, '')}`;
	}

	async function gunzipJson(response) {
		if (!response.ok) throw new Error(`HTTP ${response.status} for ${response.url}`);
		const bytes = await response.arrayBuffer();
		if (typeof DecompressionStream === 'undefined') throw new Error('This browser cannot decompress forecast assets');
		const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
		return JSON.parse(await new Response(stream).text());
	}

	async function fetchGzipJson(url, cache = 'force-cache') {
		return gunzipJson(await fetch(url, {cache}));
	}

	async function ensureEra5AnalysisSeries() {
		if (!config.analysisSeries) return null;
		if (!era5AnalysisSeriesPromise) era5AnalysisSeriesPromise = fetchGzipJson(config.analysisSeries).then(value => {
			if (value.schema !== 'mla-forecast-era5-analysis-series-v1' || !value.tracks) throw new Error('Unsupported ERA5 analysis-series asset');
			return value;
		}).catch(error => { era5AnalysisSeriesPromise = null; throw error; });
		return era5AnalysisSeriesPromise;
	}

	function reanalysisBase() {
		return String(config.reanalysisBase || '').replace(/\/$/, '');
	}

	async function ensureReanalysisManifest() {
		if (reanalysisManifestPromise) return reanalysisManifestPromise;
		const base = reanalysisBase();
		if (!base) throw new Error('Matched reanalysis tracks are not configured');
		reanalysisManifestPromise = (async () => {
			const response = await fetch(`${base}/manifest.json`, {cache: 'no-store'});
			if (!response.ok) throw new Error(`HTTP ${response.status} for the reanalysis inventory`);
			const value = await response.json();
			if (value.schema !== 'lps-atlas-reanalysis-manifest-v1' || !value.sources) throw new Error('Unsupported reanalysis inventory');
			reanalysisManifest = value;
			return value;
		})().catch(error => { reanalysisManifestPromise = null; throw error; });
		return reanalysisManifestPromise;
	}

	function reanalysisMonth(timeMs) {
		return Number.isFinite(timeMs) ? new Date(timeMs).toISOString().slice(0, 7).replace('-', '') : '';
	}

	function nativeReanalysisAvailable(source, timeMs) {
		const definition = reanalysisManifest && reanalysisManifest.sources[source];
		const native = definition && definition.native_tracks;
		const month = reanalysisMonth(timeMs);
		return Boolean(definition && definition.status === 'ready' && native && month >= native.start_month && month <= native.end_month);
	}

	function indexNativeReanalysisAsset(source, month, value) {
		if (
			value.schema !== 'lps-atlas-reanalysis-native-month-v1'
			|| String(value.source).toLowerCase() !== source
			|| value.month !== month
			|| !value.tracks
		) throw new Error(`Incompatible ${ANALYSIS_TRACKS[source].label} source-native track asset`);
		value.tracksByDay = new Map();
		for (const [trackId, points] of Object.entries(value.tracks)) {
			const days = new Set((points || []).map(point => new Date(Number(point[0]) * HOUR_MS).toISOString().slice(0, 10)));
			for (const day of days) {
				if (!value.tracksByDay.has(day)) value.tracksByDay.set(day, []);
				value.tracksByDay.get(day).push({id: trackId, points});
			}
		}
		return value;
	}

	async function ensureNativeReanalysisMonth(source, timeMs) {
		const month = reanalysisMonth(timeMs);
		const key = `${source}:${month}`;
		if (nativeReanalysisAssets.has(key)) return nativeReanalysisAssets.get(key);
		if (nativeReanalysisLoads.has(key)) return nativeReanalysisLoads.get(key);
		const promise = (async () => {
			const manifest = await ensureReanalysisManifest();
			const definition = manifest.sources[source];
			const native = definition && definition.native_tracks;
			if (!definition || definition.status !== 'ready' || !native || month < native.start_month || month > native.end_month) return null;
			const relative = String(native.url_template || '').replace('{month}', month);
			if (!relative || relative.includes('{month}')) throw new Error(`${ANALYSIS_TRACKS[source].label} source-native track URL is invalid`);
			const url = /^https?:\/\//.test(relative) ? relative : `${reanalysisBase()}/${relative.replace(/^\//, '')}`;
			const asset = indexNativeReanalysisAsset(source, month, await fetchGzipJson(url, 'no-store'));
			nativeReanalysisAssets.set(key, asset);
			return asset;
		})();
		nativeReanalysisLoads.set(key, promise);
		try { return await promise; }
		finally { nativeReanalysisLoads.delete(key); }
	}

	function nativeReanalysisTracksOnDay(source, timeMs) {
		const asset = nativeReanalysisAssets.get(`${source}:${reanalysisMonth(timeMs)}`);
		if (!asset || !asset.tracksByDay) return [];
		return asset.tracksByDay.get(new Date(timeMs).toISOString().slice(0, 10)) || [];
	}

	async function ensureArchiveNativeReanalyses() {
		if (state.mode === 'latest') return;
		const target = currentValidTime() == null ? archiveTargetTime() : currentValidTime();
		if (!Number.isFinite(target)) return;
		await Promise.allSettled(ALTERNATIVE_ANALYSIS_KEYS
			.filter(source => state.analysisSources.has(source) && nativeReanalysisAvailable(source, target))
			.map(source => ensureNativeReanalysisMonth(source, target)));
	}

	async function initialiseReanalysisTracks() {
		try {
			await ensureReanalysisManifest();
			await ensureArchiveNativeReanalyses();
			if (state.mode === 'archive' && state.archiveManifestLoaded) {
				populateArchiveTimeControls();
				populateArchive(false);
			}
			render();
		} catch (error) {
			console.warn('Matched reanalysis tracks unavailable', error);
		}
	}

	function firstSustainedTrackCoalescence(first, second) {
		const secondByStep = new Map((second.points || []).map(point => [Number(point[0]), point]));
		let runStart = null;
		let previousStep = null;
		for (const point of [...(first.points || [])].sort((a, b) => Number(a[0]) - Number(b[0]))) {
			const step = Number(point[0]);
			const other = secondByStep.get(step);
			if (!other) continue;
			const close = haversineKm(point[1], point[2], other[1], other[2]) <= 75;
			if (!close) runStart = null;
			else {
				if (runStart == null || previousStep == null || step !== previousStep + 1) runStart = step;
				if (step - runStart + 1 >= 6) return runStart;
			}
			previousStep = step;
		}
		return null;
	}

	function forecastTrackRank(track) {
		const points = track.points || [];
		const start = points.length ? Math.min(...points.map(point => Number(point[0]))) : Infinity;
		const observed = points.filter(point => String(point[point.length - 1]).toLowerCase() === 'o').length;
		return [start, -observed, String(track.id)];
	}

	function rankBefore(first, second) {
		for (let index = 0; index < first.length; index++) {
			if (first[index] === second[index]) continue;
			return first[index] < second[index];
		}
		return true;
	}

	function coalescedContinuationRank(track, mergeStep, keeperId) {
		const encounter = (track.points || []).filter(point => {
			const step = Number(point[0]);
			return step >= mergeStep && step < mergeStep + 6;
		});
		const observed = encounter.filter(point => String(point[point.length - 1]).toLowerCase() === 'o').length;
		const vorticity = encounter.map(point => Number(point[3])).filter(Number.isFinite).sort((a, b) => a - b);
		const middle = Math.floor(vorticity.length / 2);
		const medianVorticity = !vorticity.length ? -Infinity
			: vorticity.length % 2 ? vorticity[middle]
			: 0.5 * (vorticity[middle - 1] + vorticity[middle]);
		return [-observed, -medianVorticity, track.id === keeperId ? 0 : 1, String(track.id)];
	}

	function refreshForecastTrack(track) {
		track.points = [...(track.points || [])].sort((a, b) => Number(a[0]) - Number(b[0]));
		if (!track.points.length) return track;
		track.start_step = Number(track.points[0][0]);
		track.end_step = Number(track.points[track.points.length - 1][0]);
		const vorticity = track.points.map(point => Number(point[3])).filter(Number.isFinite);
		const pressureDeficit = track.points.map(point => Number(point[4])).filter(Number.isFinite);
		const mslp = track.points.map(point => Number(point[5])).filter(Number.isFinite);
		const category = track.points.map(point => Number(point[6])).filter(Number.isFinite);
		if (vorticity.length) track.max_vorticity = Math.max(...vorticity);
		if (pressureDeficit.length) track.max_pressure_deficit = Math.max(...pressureDeficit);
		if (mslp.length) track.minimum_mslp = Math.min(...mslp);
		if (category.length) track.maximum_provisional_category = Math.max(...category);
		track.observed_support_hours = track.points.filter(point => String(point[point.length - 1]).toLowerCase() === 'o').length;
		return track;
	}

	function coalesceLegacyForecastPayload(payload) {
		if (!payload || !Array.isArray(payload.tracks) || payload._coalescenceChecked) return payload;
		Object.defineProperty(payload, '_coalescenceChecked', {value: true});
		let tracks = payload.tracks.map(track => ({...track, points: [...(track.points || [])]}));
		const audit = [];
		while (true) {
			const byMember = new Map();
			for (const track of tracks) {
				const member = String(track.member || 'det');
				if (!byMember.has(member)) byMember.set(member, []);
				byMember.get(member).push(track);
			}
			let match = null;
			for (const [member, values] of byMember) {
				for (let firstIndex = 0; firstIndex < values.length && !match; firstIndex++) {
					for (let secondIndex = firstIndex + 1; secondIndex < values.length; secondIndex++) {
						const mergeStep = firstSustainedTrackCoalescence(values[firstIndex], values[secondIndex]);
						if (mergeStep != null) { match = {member, first: values[firstIndex], second: values[secondIndex], mergeStep}; break; }
					}
				}
				if (match) break;
			}
			if (!match) break;
			const firstRank = forecastTrackRank(match.first);
			const secondRank = forecastTrackRank(match.second);
			const keeper = rankBefore(firstRank, secondRank) ? match.first : match.second;
			const terminated = keeper === match.first ? match.second : match.first;
			const continuation = rankBefore(
				coalescedContinuationRank(match.first, match.mergeStep, keeper.id),
				coalescedContinuationRank(match.second, match.mergeStep, keeper.id)
			) ? match.first : match.second;
			keeper.points = [
				...(keeper.points || []).filter(point => Number(point[0]) < match.mergeStep),
				...(continuation.points || []).filter(point => Number(point[0]) >= match.mergeStep)
			];
			terminated.points = (terminated.points || []).filter(point => Number(point[0]) < match.mergeStep);
			refreshForecastTrack(keeper);
			refreshForecastTrack(terminated);
			if (!terminated.points.length) tracks = tracks.filter(track => track !== terminated);
			audit.push({member: match.member, kept: String(keeper.id), terminated: String(terminated.id), continuation: String(continuation.id), mergeStep: match.mergeStep});
		}
		payload.tracks = tracks;
		if (audit.length && Array.isArray(payload.systems)) {
			const tracksById = new Map(tracks.map(track => [String(track.id), track]));
			payload.systems = payload.systems.map(system => {
				const systemTracks = (system.track_ids || []).map(id => tracksById.get(String(id))).filter(Boolean);
				if (!systemTracks.length) return null;
				const members = [...new Set(systemTracks.map(track => String(track.member || 'det')))];
				return {
					...system,
					track_ids: systemTracks.map(track => track.id),
					members,
					member_count: members.length,
					start_step: Math.min(...systemTracks.map(track => Number(track.start_step))),
					end_step: Math.max(...systemTracks.map(track => Number(track.end_step)))
				};
			}).filter(Boolean);
		}
		return payload;
	}

	async function fetchEntryPayload(entry, tracksOnly) {
		const preferred = tracksOnly && entry.tracks_url ? entry.tracks_url : entry.url;
		try {
			return coalesceLegacyForecastPayload(await fetchGzipJson(joinUrl(config.forecastBase, preferred)));
		} catch (error) {
			if (preferred === entry.url) throw error;
			console.warn(`Track sidecar unavailable for ${preferred}; using full payload`, error);
			return coalesceLegacyForecastPayload(await fetchGzipJson(joinUrl(config.forecastBase, entry.url)));
		}
	}

	async function fetchManifest() {
		let lastError = new Error('Forecast manifest is unavailable');
		for (let attempt = 0; attempt < 3; attempt += 1) {
			try {
				const suffix = `?v=${Date.now()}-${attempt}`;
				let response = await fetch(`${joinUrl(config.forecastBase, 'latest-manifest.json.gz')}${suffix}`, {cache: 'no-store'});
				let value;
				if (response.ok) value = await gunzipJson(response);
				else {
					response = await fetch(`${joinUrl(config.forecastBase, 'manifest.json')}${suffix}`, {cache: 'no-store'});
					if (!response.ok) throw new Error(`Forecast manifest returned HTTP ${response.status}`);
					value = await response.json();
				}
				if (value.schema !== 'mla-forecast-manifest-v1') throw new Error('Unsupported forecast manifest');
				return value;
			} catch (error) {
				lastError = error;
				if (attempt < 2) await new Promise(resolve => setTimeout(resolve, 300 * (attempt + 1)));
			}
		}
		throw lastError;
	}

	async function fetchArchiveManifest() {
		// Reuse the sizeable archive index across reloads, but refresh its URL
		// every five minutes so recently published cycles still appear promptly.
		const revision = Math.floor(Date.now() / (5 * 60 * 1000));
		let response = await fetch(`${joinUrl(config.forecastBase, 'archive-manifest.json.gz')}?v=${revision}`);
		let value;
		if (response.ok) value = await gunzipJson(response);
		else {
			response = await fetch(`${joinUrl(config.forecastBase, 'manifest.json')}?v=${revision}`);
			if (!response.ok) throw new Error(`Archive manifest returned HTTP ${response.status}`);
			value = await response.json();
		}
		if (value.schema !== 'mla-forecast-manifest-v1') throw new Error('Unsupported archive manifest');
		return value;
	}

	async function ensureArchiveManifest() {
		if (state.archiveManifestLoaded) return state.manifest;
		if (state.archiveManifestLoad) return state.archiveManifestLoad;
		state.archiveManifestLoad = fetchArchiveManifest().then(value => {
			state.manifest = {...state.manifest, ...value};
			state.archiveManifestLoaded = true;
			state.archiveEntriesCache = null;
			state.archiveStarts = null;
			state.archiveAvailability = null;
			return state.manifest;
		}).finally(() => { state.archiveManifestLoad = null; });
		return state.archiveManifestLoad;
	}

	async function ensureArchiveVerification() {
		if (state.verificationSummary) return state.verificationSummary;
		if (state.verificationLoad) return state.verificationLoad;
		state.verificationLoad = fetchGzipJson(
			`${joinUrl(config.forecastBase, 'verification-summary.json.gz')}?v=${Date.now()}`,
			'no-store'
		).then(value => {
			if (value.schema !== 'mla-forecast-archive-verification-v1') throw new Error('Unsupported forecast-verification evidence');
			state.verificationSummary = value;
			const models = Object.keys(value.models || {});
			if (!state.hasVerificationModelPreference) {
				const preferred = ['gfs', 'ifs', 'ukmo-global', 'tigge-ecmwf', 'tigge-ncep'];
				state.verificationModels = new Set(preferred.filter(model => models.includes(model)));
				if (!state.verificationModels.size) state.verificationModels = new Set(models.slice(0, 5));
			}
			return value;
		}).finally(() => { state.verificationLoad = null; });
		return state.verificationLoad;
	}

	function notice(message, tone, retry) {
		const node = $('#mlaForecastNotice');
		node.hidden = !message;
		node.dataset.tone = tone || '';
		node.querySelector('span').textContent = message;
		$('#mlaForecastRetry').hidden = !retry;
	}

	function formatUtc(value, includeTime) {
		const date = new Date(value);
		if (!Number.isFinite(date.getTime())) return '—';
		return new Intl.DateTimeFormat('en-GB', {
			timeZone: 'UTC', day: '2-digit', month: 'short', year: 'numeric',
			hour: includeTime === false ? undefined : '2-digit', minute: includeTime === false ? undefined : '2-digit',
			hourCycle: 'h23', timeZoneName: includeTime === false ? undefined : 'short'
		}).format(date);
	}

	function versionLabel(value) {
		return value && value.label && value.label !== 'Version not yet crosswalked' ? value.label : '';
	}

	function modelTrackColour(id, fallback) {
		return MODEL_TRACK_COLOURS[id] || fallback || '#0057b8';
	}

	function colourChannels(value) {
		const match = String(value).match(/^#([0-9a-f]{2})([0-9a-f]{2})([0-9a-f]{2})$/i);
		return match ? match.slice(1).map(channel => parseInt(channel, 16)) : [0, 87, 184];
	}

	function colourWithAlpha(value, alpha) {
		return `rgba(${colourChannels(value).join(',')},${clamp(Number(alpha), 0, 1)})`;
	}

	function mixColour(first, second, amount) {
		const a = colourChannels(first), b = colourChannels(second);
		const weight = clamp(Number(amount) || 0, 0, 1);
		return `#${a.map((channel, index) => Math.round(channel * (1 - weight) + b[index] * weight).toString(16).padStart(2, '0')).join('')}`;
	}

	function modelLeadColour(id, fallback, lead, maximumLead) {
		const base = modelTrackColour(id, fallback);
		const fraction = maximumLead > 0 ? clamp(Number(lead) / Number(maximumLead), 0, 1) : 0;
		// Keep model hues recognisable at long leads; use dark-to-light shades
		// without washing every model out towards the same pale background.
		return fraction <= .5
			? mixColour(base, '#000000', .18 * (1 - 2 * fraction))
			: mixColour(base, '#ffffff', .24 * (2 * fraction - 1));
	}

	function setShowMembers(value) {
		state.showMembers = Boolean(value);
		$('#mlaForecastMembers').checked = state.showMembers;
		$('#mlaForecastArchiveMembers').checked = state.showMembers;
		persistPreferences();
	}

	async function loadBoundary() {
		if (!config.geoCountryEndpoint || !config.soiBoundary) return null;
		const override = new URLSearchParams(location.search).get('boundary');
		if (override === 'natural-earth') return null;
		let country = override === 'soi' ? 'IN' : '';
		if (!country) {
			const controller = new AbortController();
			const timeout = setTimeout(() => controller.abort(), 3500);
			try {
				const response = await fetch(config.geoCountryEndpoint, {cache: 'no-store', referrerPolicy: 'no-referrer', signal: controller.signal});
				if (response.ok) country = String((await response.json()).country || '').toUpperCase();
			} catch (error) {
				console.warn('Forecast boundary lookup unavailable', error);
			} finally { clearTimeout(timeout); }
		}
		if (country !== 'IN') return null;
		try {
			const value = await fetchGzipJson(config.soiBoundary);
			return value.schema === 'monsoon-low-atlas-soi-boundary-v1' ? value : null;
		} catch (error) {
			console.warn('Forecast Survey of India boundary unavailable', error);
			return null;
		}
	}

	async function loadGeography() {
		const core = await fetchGzipJson(config.core);
		state.era5Catalogue = indexEra5Catalogue(core);
		return core.geo;
	}

	function indexEra5Catalogue(core) {
		const fields = Object.fromEntries(core.track_fields.map((field, index) => [field, index]));
		const tracksByDay = new Map();
		for (let index = 0; index < core.tracks.length; index++) {
			const row = core.tracks[index];
			const track = {id: String(row[fields.id]), start: Number(row[fields.start_ms]), end: Number(row[fields.end_ms]), path: core.paths[index], points: null};
			for (let day = Math.floor(track.start / (24 * HOUR_MS)); day <= Math.floor(track.end / (24 * HOUR_MS)); day++) {
				if (!tracksByDay.has(day)) tracksByDay.set(day, []);
				tracksByDay.get(day).push(track);
			}
		}
		return {start: Date.parse(core.meta.coverage_start), end: Date.parse(core.meta.coverage_end), tracksByDay};
	}

	function era5CatalogueAvailable(timeMs) {
		const catalogue = state.era5Catalogue;
		return Boolean(catalogue && Number.isFinite(timeMs) && timeMs >= catalogue.start && timeMs <= catalogue.end);
	}

	function era5CatalogueTracksOnDay(timeMs) {
		return era5CatalogueAvailable(timeMs) ? state.era5Catalogue.tracksByDay.get(Math.floor(timeMs / (24 * HOUR_MS))) || [] : [];
	}

	function era5CataloguePoints(track) {
		if (track.points) return track.points;
		let index = 0, latitude = 0, longitude = 0;
		const points = [], encoded = track.path;
		function delta() {
			let result = 0, shift = 0, item;
			do {
				item = encoded.charCodeAt(index++) - 63;
				result |= (item & 31) << shift;
				shift += 5;
			} while (item >= 32 && index <= encoded.length);
			return result & 1 ? ~(result >> 1) : result >> 1;
		}
		while (index < encoded.length) {
			latitude += delta(); longitude += delta();
			points.push([track.start / HOUR_MS + points.length, longitude / 10000, latitude / 10000]);
		}
		track.points = points;
		return points;
	}

	function preferredModel() {
		const available = Object.keys(state.manifest.latest || {});
		for (const id of ['ifs', 'aifs', 'aigfs', 'gfs', 'weathernext2', 'ifs-ens', 'aifs-ens', 'aigefs', 'gefs']) if (available.includes(id)) return id;
		return available[0] || '';
	}

	function activeEntry(modelId) {
		if (!state.manifest) return null;
		if (state.mode === 'latest' && state.isolateSystem && state.selectedGroupKeys.size) {
			const runKey = [...state.selectedGroupKeys].map(runKeyFromSystemKey).find(key => key.startsWith(`${modelId}:`));
			if (runKey) {
				const cycle = runKey.slice(modelId.length + 1);
				const pinned = [
					...(((state.manifest.recent || {})[modelId]) || []),
					(state.manifest.latest || {})[modelId]
				].filter(Boolean).find(entry => String(entry.cycle) === cycle);
				if (pinned) return pinned;
			}
		}
		if (state.initialization === 'latest') return (state.manifest.latest || {})[modelId] || null;
		return ((state.manifest.recent || {})[modelId] || []).find(entry => String(entry.cycle) === String(state.initialization)) || null;
	}

	function payloadKey(modelId, entry) {
		return `${modelId}:${entry ? entry.cycle : ''}`;
	}

	function requestedLatestRuns() {
		if (!state.manifest) return [];
		const definitions = new Map((state.manifest.models || []).map(model => [model.id, model]));
		return [...state.selectedModels]
			.map(modelId => ({model: definitions.get(modelId) || modelDefinition(modelId), entry: activeEntry(modelId)}))
			.filter(item => item.entry);
	}

	function populateInitializationControls() {
		const select = $('#mlaForecastInitialization');
		if (!select || !state.manifest) return;
		const selected = [...state.selectedModels];
		const cycles = new Map();
		for (const modelId of selected) for (const entry of [
			...(((state.manifest.recent || {})[modelId]) || []),
			(state.manifest.latest || {})[modelId]
		].filter(Boolean)) {
			const key = String(entry.cycle || '');
			if (!key) continue;
			if (!cycles.has(key)) cycles.set(key, {utc: entry.cycle_utc, models: new Set()});
			cycles.get(key).models.add(modelId);
		}
		const options = [...cycles.entries()].sort((a, b) => String(b[0]).localeCompare(String(a[0])));
		if (state.initialization !== 'latest' && !cycles.has(String(state.initialization))) state.initialization = 'latest';
		select.innerHTML = selected.length
			? '<option value="latest">Latest available for each model</option>' + options.map(([cycle, item]) => `<option value="${esc(cycle)}">${esc(formatUtc(item.utc))} · ${item.models.size}/${selected.length} models</option>`).join('')
			: '<option value="latest">Select a model to see cycles</option>';
		select.value = state.initialization;
		select.disabled = !selected.length;
		updateLatestMemberCounts();
		persistPreferences();
	}

	function buildModelControls() {
		const latest = state.manifest.latest || {};
		const definitions = new Map((state.manifest.models || []).map(model => [model.id, model]));
		const models = OPERATIONAL_MODEL_ORDER.map(id => definitions.get(id) || (
			id === 'mogreps-g'
				? {id, label: 'MOGREPS-G', centre: 'Met Office', kind: 'ensemble', colour: MODEL_TRACK_COLOURS[id]}
				: {id, label: id.toUpperCase(), kind: ['gfs', 'aigfs', 'graphcast-noaa', 'graphcast-ifs-noaa', 'ifs', 'aifs'].includes(id) ? 'deterministic' : 'ensemble', colour: MODEL_TRACK_COLOURS[id]}
		));
		if (!state.hasModelPreference) {
			for (const model of models) if (model.kind === 'deterministic' && latest[model.id]) state.selectedModels.add(model.id);
			if (!state.selectedModels.size && preferredModel()) state.selectedModels.add(preferredModel());
			state.hasModelPreference = true;
		}
		const modelChoice = model => {
			const entry = latest[model.id];
			const checked = state.selectedModels.has(model.id);
			const attempt = (state.manifest.attempts || {})[model.id];
			const unavailable = attempt && attempt.message ? ` · Last attempt: ${attempt.message}` : '';
			const title = entry ? `${model.label} initialized ${formatUtc(entry.cycle_utc)}` : `${model.label} unavailable${unavailable}`;
			return `<label class="mla-forecast-model-choice" style="--model-colour:${esc(modelTrackColour(model.id, model.colour))}" title="${esc(title)}"><input type="checkbox" value="${esc(model.id)}" ${checked ? 'checked' : ''} ${entry ? '' : 'disabled'}><i aria-hidden="true"></i><span>${esc(model.label)}</span>${entry ? `<small data-forecast-members="${esc(model.id)}"></small>` : '<em>Unavailable</em>'}</label>`;
		};
		const grouped = [
			['Deterministic', models.filter(model => model.kind !== 'ensemble')],
			['Ensemble', models.filter(model => model.kind === 'ensemble')]
		];
		$('#mlaForecastModelChecks').innerHTML = grouped.map(([label, values]) => `<section class="mla-forecast-model-group" aria-label="${esc(label)} models"><strong>${esc(label)}</strong><div>${values.map(modelChoice).join('')}</div></section>`).join('');
		setShowMembers(state.showMembers);
		if (state.archiveManifestLoaded) populateArchiveTimeControls();
		populateInitializationControls();
		populateWeatherModels();
		persistPreferences();
	}

	function archiveEntries() {
		if (!state.manifest) return [];
		if (state.archiveEntriesCache) return state.archiveEntriesCache;
		const entries = [...(state.manifest.archive || []), ...(state.manifest.tigge_archive || [])];
		const unique = new Map();
		for (const entry of entries) {
			const key = `${entry.model}:${entry.cycle}`;
			if (!unique.has(key)) unique.set(key, entry);
		}
		state.archiveEntriesCache = [...unique.values()];
		return state.archiveEntriesCache;
	}

	function archiveModelVisible(id) {
		return !state.archiveModels.size || state.archiveModels.has(id);
	}

	// A run can be valid on a day even when no run started on that day.
	// Only a published plan can establish that an absent run was expected.
	function archiveStarts() {
		if (state.archiveStarts) return state.archiveStarts;
		const dates = new Map(), published = new Set(), models = new Set(), gaps = new Map(), backlog = new Map();
		const day = date => {
			if (!dates.has(date)) dates.set(date, {runs: [], missing: [], pending: []});
			return dates.get(date);
		};
		for (const entry of archiveEntries()) {
			published.add(payloadKey(entry.model, entry));
			models.add(entry.model);
			day(entry.cycle_utc.slice(0, 10)).runs.push(entry);
		}
		const planned = new Set(state.manifest.planned_backfill_cycles || []);
		const missing = new Set((state.manifest.missing_cycles || []).filter(key => !planned.has(key)));
		for (const [keys, field, totals] of [[missing, 'missing', gaps], [planned, 'pending', backlog]]) {
			for (const key of keys) {
				const match = /^([a-z0-9-]+):(\d{4})(\d\d)(\d\d)(\d\d)$/.exec(key);
				if (!match || published.has(key)) continue;
				const [, model, year, month, date, hour] = match;
				const stamp = `${year}-${month}-${date}T${hour}:00:00Z`;
				if (!Number.isFinite(Date.parse(stamp)) || new Date(stamp).toISOString().slice(0, 13) !== stamp.slice(0, 13)) continue;
				day(stamp.slice(0, 10))[field].push({model, hour});
				models.add(model);
				totals.set(model, (totals.get(model) || 0) + 1);
			}
		}
		for (const id of state.archiveModels) if (!models.has(id)) state.archiveModels.delete(id);
		state.archiveStarts = {dates, models: archiveModelOrder(models), gaps, backlog};
		return state.archiveStarts;
	}

	function startSummary(date) {
		const day = archiveStarts().dates.get(date);
		const runs = day ? day.runs.filter(entry => archiveModelVisible(entry.model)) : [];
		const missing = day ? day.missing.filter(entry => archiveModelVisible(entry.model)) : [];
		const pending = day ? day.pending.filter(entry => archiveModelVisible(entry.model)) : [];
		const hours = runs.map(entry => entry.cycle_utc.slice(11, 13)).sort();
		const times = state.archiveModels.size === 1 && hours.length ? ` at ${hours.join(', ')} UTC` : '';
		let label = `${runs.length} published start${runs.length === 1 ? '' : 's'}${times}`;
		if (missing.length) {
			const byModel = new Map();
			for (const {model, hour} of missing) {
				if (!byModel.has(model)) byModel.set(model, []);
				byModel.get(model).push(hour);
			}
			label += '. Missing ' + [...byModel].map(([id, times]) => `${modelDefinition(id).label} ${times.sort().join(', ')} UTC`).join(' · ');
		}
		if (pending.length) {
			const times = state.archiveModels.size === 1 ? ` at ${pending.map(entry => entry.hour).sort().join(', ')} UTC` : '';
			label += `. ${pending.length} TIGGE start${pending.length === 1 ? '' : 's'} awaiting backfill${times}`;
		}
		return {count: runs.length, gaps: missing.length, pending: pending.length, label};
	}

	function ensembleStatus(model, entry, payload) {
		if (!entry && !payload) return null;
		const available = payload?.members?.available ?? entry?.members_available;
		const expected = payload?.members?.expected ?? entry?.members_expected;
		if (Number.isInteger(expected) && expected > 1 && Number.isInteger(available) && available >= 0) {
			const partial = available < expected;
			const count = `${available}/${expected}`;
			return {count, partial, label: `${partial ? 'Partial ensemble · ' : ''}${count} members`};
		}
		if (model.kind !== 'ensemble') return null;
		return {count: '?', partial: false, label: 'Member count unavailable'};
	}

	function updateLatestMemberCounts() {
		for (const node of root.querySelectorAll('[data-forecast-members]')) {
			const id = node.dataset.forecastMembers;
			const entry = activeEntry(id);
			const status = ensembleStatus(modelDefinition(id), entry, state.latestPayloads.get(payloadKey(id, entry)));
			node.classList.toggle('is-partial', Boolean(status?.partial));
			node.textContent = status ? (status.partial ? `Partial ${status.count}` : status.count) : entry ? '' : 'No run';
			node.title = status?.label || '';
			node.setAttribute('aria-label', status?.label || node.textContent);
			const parent = node.closest('label');
			parent.title = entry ? `${formatUtc(entry.cycle_utc)}${status ? ' · ' + status.label : ''}` : 'No published run for this start time';
		}
	}

	function archiveCycleGroups(entries) {
		const cycles = new Map();
		for (const entry of entries) {
			const cycle = String(entry.cycle);
			if (!cycles.has(cycle)) cycles.set(cycle, {cycle, time: entry.cycle_utc, models: new Set()});
			cycles.get(cycle).models.add(entry.model);
		}
		return [...cycles.values()].sort((a, b) => b.cycle.localeCompare(a.cycle));
	}

	function renderArchiveFilters(entries) {
		const modelSelect = $('#mlaForecastArchiveModel');
		const cycleSelect = $('#mlaForecastArchiveCycle');
		const filter = state.archiveModels;
		const counts = new Map();
		for (const entry of entries) counts.set(entry.model, (counts.get(entry.model) || 0) + 1);
		const choices = archiveStarts().models.filter(id => !filter.has(id));
		modelSelect.innerHTML = (filter.size ? '<option value="+" disabled selected>Add a model</option>' : '') +
			'<option value="">All models</option>' + choices.map(id => {
				const n = counts.get(id) || 0;
				return `<option value="${esc(id)}">${esc(modelDefinition(id).label)} · ${n} run${n === 1 ? '' : 's'}</option>`;
			}).join('');
		$('#mlaForecastArchiveModelTags').innerHTML = [...filter].map(id => {
			const label = modelDefinition(id).label;
			return `<button type="button" class="mla-btn mla-btn-small" data-remove-model="${esc(id)}" aria-label="Remove ${esc(label)}">${esc(label)} ×</button>`;
		}).join('');
		const filtered = entries.filter(entry => archiveModelVisible(entry.model));
		const cycles = archiveCycleGroups(filtered);
		const nModels = filter.size || counts.size;
		const shared = item => item.models.size === nModels;
		const options = list => list.map(item =>
			`<option value="${esc(item.cycle)}">${esc(formatUtc(item.time))} · ${item.models.size}/${nModels} model${nModels === 1 ? '' : 's'}</option>`
		).join('');
		const common = cycles.filter(shared), other = cycles.filter(item => !shared(item));
		const group = (name, list) => list.length ? `<optgroup label="${name}">${options(list)}</optgroup>` : '';
		const chosen = cycles.find(item => item.cycle === state.archiveCycle);
		cycleSelect.innerHTML = '<option value="">All initialisations</option>' +
			(state.archiveCycle && !chosen ? `<option value="${esc(state.archiveCycle)}">${esc(state.archiveCycle)} · No matching runs</option>` : '') +
			group('All models in view', common) + group('Some models in view', other);
		cycleSelect.value = state.archiveCycle;
		cycleSelect.disabled = !cycles.length && !state.archiveCycle;
		const load = $('#mlaForecastArchiveCompare');
		const n = chosen ? chosen.models.size : 0;
		load.disabled = !n || [...chosen.models].every(id => state.archiveSelected.has(`${id}:${chosen.cycle}`));
		load.textContent = n ? (load.disabled ? `${n} selected` : `Load ${n} run${n === 1 ? '' : 's'}`) : 'Load runs';
		const messages = [];
		if (filter.size > 1 && !common.length && !state.archiveCycle) messages.push('No start time covers all selected models.');
		const absent = [...filter].filter(id => chosen ? !chosen.models.has(id) : !counts.has(id));
		if (absent.length) messages.push(`No matching run for ${absent.map(id => modelDefinition(id).label).join(', ')}.`);
		if (state.archiveDate) messages.push(`${state.archiveDate} · ${startSummary(state.archiveDate).label}.`);
		$('#mlaForecastArchiveFilterStatus').textContent = messages.join(' ');
		return filtered.filter(entry => !state.archiveCycle || String(entry.cycle) === state.archiveCycle);
	}

	function bindArchiveFilters() {
		const label = $('#mlaForecastArchiveMembersLabel');
		label.insertAdjacentHTML('beforebegin', `
			<div class="mla-archive-filters">
				<label class="mla-field"><span class="mla-label">Archive models</span>
					<select class="mla-select" id="mlaForecastArchiveModel" aria-describedby="mlaForecastArchiveFilterStatus"><option>All models</option></select>
				</label>
				<label class="mla-field"><span class="mla-label">Common initialisation (UTC)</span>
					<select class="mla-select" id="mlaForecastArchiveCycle" aria-describedby="mlaForecastArchiveFilterStatus"><option>All initialisations</option></select>
				</label>
				<button class="mla-btn mla-btn-small" id="mlaForecastArchiveCompare" type="button" disabled>Load runs</button>
			</div>
			<div class="mla-archive-filter-info"><span id="mlaForecastArchiveModelTags"></span><span id="mlaForecastArchiveFilterStatus" role="status"></span></div>`);
		$('.mla-archive-filters').append(label);
		$('.mla-forecast-calendar-head p').textContent = 'Bars show valid forecasts. Counts show published UTC starts. P marks planned TIGGE backfill.';
		$('#mlaForecastArchiveModel').addEventListener('change', event => {
			if (event.target.value) state.archiveModels.add(event.target.value);
			else state.archiveModels.clear();
			populateArchive(false);
		});
		$('#mlaForecastArchiveModelTags').addEventListener('click', event => {
			const button = event.target.closest('[data-remove-model]');
			if (!button) return;
			state.archiveModels.delete(button.dataset.removeModel);
			populateArchive(false);
			$('#mlaForecastArchiveModel').focus();
		});
		$('#mlaForecastArchiveCycle').addEventListener('change', event => {
			state.archiveCycle = event.target.value;
			populateArchive(false);
		});
		$('#mlaForecastArchiveCompare').addEventListener('click', () => {
			if (state.archiveCycle) loadArchiveRuns(filteredArchive());
		});
	}

	function archiveAvailability() {
		if (state.archiveAvailability) return state.archiveAvailability;
		const dates = new Map();
		for (const entry of archiveEntries()) {
			const start = new Date(entry.valid_start_utc || entry.cycle_utc).getTime();
			const end = new Date(entry.valid_end_utc).getTime();
			if (!Number.isFinite(start) || !Number.isFinite(end)) continue;
			for (let time = start; time <= end; time += 6 * 3600000) {
				const value = new Date(time);
				const date = value.toISOString().slice(0, 10);
				const hour = String(value.getUTCHours()).padStart(2, '0');
				if (!dates.has(date)) dates.set(date, new Map());
				const hours = dates.get(date);
				if (!hours.has(hour)) hours.set(hour, {runs: 0, models: new Set()});
				const slot = hours.get(hour);
				slot.runs += 1;
				slot.models.add(entry.model);
			}
		}
		state.archiveAvailability = dates;
		return dates;
	}

	function archiveMonths() {
		const months = new Set([...archiveAvailability().keys(), ...archiveStarts().dates.keys()].map(date => date.slice(0, 7)));
		if (state.era5Catalogue) {
			const date = new Date(state.era5Catalogue.start);
			date.setUTCDate(1);
			while (date.getTime() <= state.era5Catalogue.end) {
				months.add(date.toISOString().slice(0, 7));
				date.setUTCMonth(date.getUTCMonth() + 1);
			}
		}
		return [...months].sort();
	}

	function archiveMonthLabel(value) {
		const date = new Date(`${value}-01T00:00:00Z`);
		return Number.isFinite(date.getTime())
			? new Intl.DateTimeFormat('en-GB', {timeZone: 'UTC', month: 'long', year: 'numeric'}).format(date)
			: value;
	}

	function chooseArchiveHour(date) {
		const slots = archiveAvailability().get(date);
		if (!slots || !slots.size) return state.archiveHour;
		const choices = [...slots].filter(([, slot]) => [...slot.models].some(archiveModelVisible));
		if (!choices.length || choices.some(([hour]) => hour === state.archiveHour)) return state.archiveHour;
		return choices.sort((a, b) => b[1].runs - a[1].runs || a[0].localeCompare(b[0]))[0][0];
	}

	function renderArchiveCalendar() {
		const node = $('#mlaForecastCalendarDays');
		const select = $('#mlaForecastCalendarMonth');
		if (!node || !select || !state.manifest) return;
		const months = archiveMonths();
		if (!months.length) {
			select.innerHTML = '<option>No processed dates</option>';
			select.disabled = true;
			node.innerHTML = '';
			return;
		}
		select.disabled = false;
		const requestedMonth = state.archiveMonth || (state.archiveDate ? state.archiveDate.slice(0, 7) : '');
		state.archiveMonth = months.includes(requestedMonth) ? requestedMonth : months[months.length - 1];
		const monthKey = months.join(',');
		if (select.dataset.months !== monthKey) {
			select.innerHTML = months.map(month => `<option value="${esc(month)}">${esc(archiveMonthLabel(month))}</option>`).join('');
			select.dataset.months = monthKey;
		}
		select.value = state.archiveMonth;
		const monthIndex = months.indexOf(state.archiveMonth);
		$('#mlaForecastCalendarPrevious').disabled = monthIndex <= 0;
		$('#mlaForecastCalendarNext').disabled = monthIndex >= months.length - 1;

		const [year, month] = state.archiveMonth.split('-').map(Number);
		const first = new Date(Date.UTC(year, month - 1, 1));
		const leading = (first.getUTCDay() + 6) % 7;
		const days = new Date(Date.UTC(year, month, 0)).getUTCDate();
		const availability = archiveAvailability();
		const monthModels = new Set();
		for (let day = 1; day <= days; day += 1) {
			const date = `${state.archiveMonth}-${String(day).padStart(2, '0')}`;
			for (const slot of (availability.get(date) || new Map()).values()) for (const model of slot.models) if (archiveModelVisible(model)) monthModels.add(model);
		}
		const legend = $('#mlaForecastCalendarLegend');
		if (legend) legend.innerHTML = archiveModelOrder(monthModels).map(modelId => {
			const model = modelDefinition(modelId);
			return `<span><i style="--calendar-model-colour:${esc(modelTrackColour(modelId, model.colour))}" aria-hidden="true"></i>${esc(model.label)}</span>`;
		}).join('');
		const cells = Array.from({length: leading}, () => '<span class="mla-forecast-calendar-empty"></span>');
		for (let day = 1; day <= days; day += 1) {
			const date = `${state.archiveMonth}-${String(day).padStart(2, '0')}`;
			const slots = availability.get(date) || new Map();
			const analysisAvailable = era5CatalogueAvailable(Date.parse(`${date}T00:00:00Z`));
			const starts = startSummary(date);
			const available = slots.size > 0 || analysisAvailable || starts.gaps > 0 || starts.pending > 0 || starts.count > 0;
			const dayModels = new Set();
			for (const slot of slots.values()) for (const model of slot.models) if (archiveModelVisible(model)) dayModels.add(model);
			const orderedModels = archiveModelOrder(dayModels);
			let details = orderedModels.length
				? orderedModels.map(modelId => modelDefinition(modelId).label).join(', ')
				: 'No valid forecasts in view';
			details = `${date} · ${starts.label} · ${details}`;
			if (analysisAvailable) {
				const count = era5CatalogueTracksOnDay(Date.parse(`${date}T00:00:00Z`)).length;
				details += ` · ERA5: ${count} active system${count === 1 ? '' : 's'}`;
			}
			const bars = orderedModels.map(modelId => {
				const model = modelDefinition(modelId);
				return `<i style="--calendar-model-colour:${esc(modelTrackColour(modelId, model.colour))}" title="${esc(model.label)}" aria-hidden="true"></i>`;
			}).join('');
			cells.push(`<button class="mla-forecast-calendar-day" type="button" data-forecast-calendar-date="${esc(date)}" aria-pressed="${state.archiveDate === date}" aria-label="${esc(details)}" title="${esc(details)}" ${available ? '' : 'disabled'}><strong>${day}</strong><small>${starts.count} <span>start${starts.count === 1 ? '' : 's'}</span>${starts.gaps ? ` <b>${starts.gaps} <span>missing</span></b>` : ''}${starts.pending ? `<br>P ${starts.pending}` : ''}</small><span class="mla-forecast-calendar-models">${bars}</span></button>`);
		}
		node.innerHTML = cells.join('');
	}

	function archiveModeLabel() {
		return 'archived';
	}

	function parseArchiveTarget(value) {
		const match = String(value || '').match(/(\d{4})[-/]?(\d{2})[-/]?(\d{2})(?:[ T]?(\d{2}))?/);
		if (!match) return null;
		const year = Number(match[1]), month = Number(match[2]), day = Number(match[3]);
		const requestedHour = match[4] == null ? Number(state.archiveHour || 0) : Number(match[4]);
		const hour = Math.max(0, Math.min(18, Math.floor(requestedHour / 6) * 6));
		const time = Date.UTC(year, month - 1, day, hour);
		const date = new Date(time);
		if (date.getUTCFullYear() !== year || date.getUTCMonth() !== month - 1 || date.getUTCDate() !== day) return null;
		return {time, date: `${match[1]}-${match[2]}-${match[3]}`, hour: String(hour).padStart(2, '0')};
	}

	function setArchiveTarget(time) {
		const date = new Date(time);
		if (!Number.isFinite(date.getTime())) return;
		state.archiveDate = date.toISOString().slice(0, 10);
		state.archiveMonth = state.archiveDate.slice(0, 7);
		state.archiveHour = String(date.getUTCHours()).padStart(2, '0');
		const calendar = $('#mlaForecastArchiveDate');
		const hour = $('#mlaForecastArchiveHour');
		if (calendar) calendar.value = state.archiveDate;
		if (hour) hour.value = state.archiveHour;
		persistPreferences();
	}

	function applyAtlasArchiveContext(detail) {
		state.archiveModels.clear();
		state.archiveCycle = '';
		const time = Number(detail && detail.time);
		if (!Number.isFinite(time)) return false;
		const date = new Date(time);
		const target = Date.UTC(
			date.getUTCFullYear(),
			date.getUTCMonth(),
			date.getUTCDate(),
			Math.floor(date.getUTCHours() / 6) * 6
		);
		setArchiveTarget(target);
		if (detail.analysis === 'compare') state.analysisSources = new Set(Object.keys(ANALYSIS_TRACKS));
		else if (Object.hasOwn(ANALYSIS_TRACKS, detail.analysis)) state.analysisSources = new Set(['era5', detail.analysis]);
		else state.analysisSources.add('era5');
		state.atlasContextTrack = Array.isArray(detail.era5Track) && detail.era5Track.length
			? {id: String(detail.system || ''), points: detail.era5Track}
			: null;
		if (typeof detail.query === 'string') $('#mlaForecastArchiveSearch').value = detail.query;
		state.mode = 'archive';
		state.archiveEntry = null;
		state.archiveSelected.clear();
		clearForecastSelection();
		persistPreferences();
		syncModeControls();
		return true;
	}

	function archiveTargetTime() {
		if (!state.archiveDate) return null;
		return Date.parse(`${state.archiveDate}T${state.archiveHour || '00'}:00:00Z`);
	}

	function atlasContextTrackActive(timeMs) {
		const points = state.atlasContextTrack && state.atlasContextTrack.points;
		if (!points || !points.length || !Number.isFinite(timeMs)) return false;
		return timeMs >= Number(points[0][0]) * HOUR_MS && timeMs <= Number(points[points.length - 1][0]) * HOUR_MS;
	}

	function entryLeadAt(entry, target) {
		const cycle = new Date(entry.cycle_utc).getTime();
		const start = new Date(entry.valid_start_utc || entry.cycle_utc).getTime();
		const end = new Date(entry.valid_end_utc).getTime();
		if (!Number.isFinite(cycle) || !Number.isFinite(start) || !Number.isFinite(end) || !Number.isFinite(target) || target < start || target > end) return null;
		const lead = (target - cycle) / 3600000;
		const rounded = Math.round(lead / 6) * 6;
		return Math.abs(lead - rounded) < .01 ? rounded : null;
	}

	function archiveNameEntries() {
		const raw = $('#mlaForecastArchiveSearch').value.trim();
		if (!raw || parseArchiveTarget(raw)) return archiveEntries();
		const query = raw.toLowerCase();
		const compact = query.replace(/[^a-z0-9]/g, '');
		return archiveEntries().filter(entry => {
			const searchable = `${entry.search_text || ''} ${entry.cycle || ''}`.toLowerCase();
			return searchable.includes(query) || (compact && searchable.replace(/[^a-z0-9]/g, '').includes(compact));
		});
	}

	function bestArchiveTarget(entries) {
		const candidates = new Map();
		for (const entry of entries) {
			const start = new Date(entry.valid_start_utc || entry.cycle_utc).getTime();
			const end = new Date(entry.valid_end_utc).getTime();
			if (!Number.isFinite(start) || !Number.isFinite(end)) continue;
			for (let time = start; time <= end; time += 6 * 3600000) {
				if (!candidates.has(time)) candidates.set(time, {runs: 0, models: new Set()});
				const item = candidates.get(time);
				item.runs += 1;
				item.models.add(entry.model);
			}
		}
		const ordered = [...candidates.entries()].sort((a, b) => b[1].models.size - a[1].models.size || b[1].runs - a[1].runs || b[0] - a[0]);
		return ordered.length ? ordered[0][0] : null;
	}

	function ensureArchiveTarget() {
		const raw = $('#mlaForecastArchiveSearch').value.trim();
		const parsed = parseArchiveTarget(raw);
		if (parsed) {
			state.archiveDate = parsed.date;
			state.archiveHour = parsed.hour;
			state.archiveMonth = parsed.date.slice(0, 7);
			persistPreferences();
		} else if (!state.archiveDate) {
			const matches = archiveNameEntries().filter(entry => archiveModelVisible(entry.model));
			const target = raw ? bestArchiveTarget(matches) : Math.max(...archiveEntries().map(entry => new Date(entry.cycle_utc).getTime()).filter(Number.isFinite));
			if (Number.isFinite(target)) setArchiveTarget(target);
		}
	}

	function populateArchiveTimeControls() {
		if (!state.manifest) return;
		const entries = archiveEntries();
		const starts = entries.map(entry => String(entry.valid_start_utc || entry.cycle_utc || '').slice(0, 10)).filter(Boolean);
		const ends = entries.map(entry => String(entry.valid_end_utc || '').slice(0, 10)).filter(Boolean);
		if (state.era5Catalogue) {
			starts.push(new Date(state.era5Catalogue.start).toISOString().slice(0, 10));
			ends.push(new Date(state.era5Catalogue.end).toISOString().slice(0, 10));
		}
		if (reanalysisManifest && reanalysisManifest.sources) for (const definition of Object.values(reanalysisManifest.sources)) {
			if (definition && definition.status === 'ready' && definition.native_tracks) {
				if (definition.coverage_start_utc) starts.push(String(definition.coverage_start_utc).slice(0, 10));
				if (definition.coverage_end_utc) ends.push(String(definition.coverage_end_utc).slice(0, 10));
			}
		}
		starts.sort(); ends.sort();
		const calendar = $('#mlaForecastArchiveDate');
		calendar.min = starts[0] || '';
		calendar.max = ends[ends.length - 1] || starts[starts.length - 1] || '';
		calendar.value = state.archiveDate;
		$('#mlaForecastArchiveHour').value = state.archiveHour;
		renderArchiveCalendar();
	}

	function renderAvailability() {
		const node = $('#mlaForecastAvailability');
		if (!node || !state.manifest || state.mode === 'latest') { if (node) node.hidden = true; return; }
		node.hidden = false;
		const entries = archiveEntries();
		if (!entries.length) {
			const metadata = state.manifest.tigge_backfill || {};
			const status = metadata.status ? ` · ${metadata.status.replaceAll('_', ' ')}` : '';
			node.innerHTML = `<summary>Archive coverage</summary><p>No processed cycles published yet${esc(status)}. Availability appears as each cycle passes atlas QA.</p>`;
			return;
		}
		const ordered = [...entries].sort((a, b) => String(a.cycle).localeCompare(String(b.cycle)));
		const groups = new Map();
		for (const entry of ordered) {
			if (!groups.has(entry.model)) groups.set(entry.model, []);
			groups.get(entry.model).push(entry);
		}
		const {gaps, backlog} = archiveStarts();
		for (const id of [...gaps.keys(), ...backlog.keys()]) if (!groups.has(id)) groups.set(id, []);
		const modelHtml = [...groups.entries()].map(([id, values]) => {
			const gapLabel = (gaps.has(id) ? ` · ${gaps.get(id)} missing` : '') +
				(backlog.has(id) ? ` · ${backlog.get(id)} awaiting backfill` : '');
			if (!values.length) return `<span class="mla-forecast-coverage-model"><strong>${esc(modelDefinition(id).label)}</strong>No published runs${gapLabel}</span>`;
			const label = values[0].model_label || id;
			const days = new Set(values.map(entry => entry.cycle_utc.slice(0, 10))).size;
			return `<span class="mla-forecast-coverage-model"><strong>${esc(label)}</strong>${values.length} runs on ${days} dates · ${esc(formatUtc(values[0].cycle_utc, false))}–${esc(formatUtc(values[values.length - 1].cycle_utc, false))}${gapLabel}</span>`;
		}).join('');
		const coverage = state.manifest.recent_coverage_days;
		const scope = coverage ? ` Missing counts cover the last ${esc(coverage)} days up to each model’s latest run and the June to September 2026 AIFS ENS plan. Planned TIGGE backfill appears separately.` : '';
		node.innerHTML = `<summary>Archive coverage</summary><p>Dates show the first and last published starts. Coverage can have gaps.${scope}</p><div class="mla-forecast-coverage-models">${modelHtml}</div>`;
	}

	function latestEntries() {
		return requestedLatestRuns().map(({model, entry}) => {
			const runKey = payloadKey(model.id, entry);
			return {model, payload: state.latestPayloads.get(runKey) || null, entry, runKey};
		});
	}

	function displayEntries() {
		if (state.mode !== 'latest') return [...state.archiveSelected].map(runKey => {
			const payload = state.fullPayloads.get(runKey) || state.archivePayloads.get(runKey);
			if (!payload) return null;
			const entry = archiveEntries().find(item => payloadKey(item.model, item) === runKey) || null;
			return {model: modelDefinition(payload.model.id), payload, entry, runKey};
		}).filter(Boolean);
		return latestEntries().filter(item => item.payload).map(item => ({...item, payload: state.fullPayloads.get(item.runKey) || item.payload}));
	}

	function weatherFields(item) {
		const embedded = Object.entries((item.payload && item.payload.weather) || {})
			.filter(([, field]) => field && typeof field === 'object' && field.shape)
			.map(([name]) => name);
		return new Set([
			...embedded,
			...((item.payload && item.payload.weather_available) || []),
			...((item.entry && item.entry.weather_fields) || [])
		]);
	}

	function populateWeatherModels() {
		const entries = displayEntries().filter(item => {
			const fields = weatherFields(item);
			return fields.size && (state.weather === 'none' || fields.has(state.weather));
		});
		if (!entries.some(item => item.runKey === state.weatherModel)) {
			const preferred = entries.find(item => item.model.id === preferredModel()) || entries[0];
			state.weatherModel = preferred ? preferred.runKey : '';
		}
		const options = entries.map(item => `<option value="${esc(item.runKey)}">${esc(`${item.model.label} · ${formatUtc(item.payload.cycle_utc)}`)}</option>`).join('') || '<option value="">No selected run with weather</option>';
		for (const selector of ['#mlaForecastWeatherModel', '#mlaForecastArchiveWeatherModel']) {
			const select = $(selector);
			if (!select) continue;
			select.innerHTML = options;
			select.value = state.weatherModel;
			select.disabled = state.weather === 'none' || !entries.length;
		}
		$('#mlaForecastWeather').value = state.weather;
		$('#mlaForecastWeather').disabled = state.mode !== 'latest' || !entries.length;
		$('#mlaForecastArchiveWeather').value = state.weather;
		$('#mlaForecastArchiveWeather').disabled = state.mode !== 'archive' || !entries.length;
	}

	function entriesAtArchiveTime() {
		const target = archiveTargetTime();
		return archiveNameEntries().filter(entry => entryLeadAt(entry, target) != null);
	}

	function filteredArchive() {
		return entriesAtArchiveTime().filter(entry => archiveModelVisible(entry.model)
			&& (!state.archiveCycle || String(entry.cycle) === state.archiveCycle));
	}

	function noArchiveMatchMessage() {
		const query = $('#mlaForecastArchiveSearch').value.trim();
		const values = archiveNameEntries().filter(entry => archiveModelVisible(entry.model));
		if (state.archiveCycle) return 'No published run matches this initialisation and valid time. Select All initialisations to see other runs.';
		if (!values.length && state.archiveModels.size) return 'No matching forecast for these models. Select All models to remove the filter.';
		if (!values.length) return `No processed archived forecast matches “${query}”. Try an official cyclone name or another valid date.`;
		const target = archiveTargetTime();
		if (!Number.isFinite(target)) return `No processed ${archiveModeLabel()} forecast matches this search.`;
		const intervalDistance = entry => {
			const start = new Date(entry.valid_start_utc || entry.cycle_utc).getTime(), end = new Date(entry.valid_end_utc).getTime();
			return target < start ? start - target : target > end ? target - end : 0;
		};
		const nearest = [...values].sort((a, b) => intervalDistance(a) - intervalDistance(b)).slice(0, 2);
		const labels = nearest.map(entry => `${entry.model_label || entry.model} ${formatUtc(entry.cycle_utc)}`).join(' / ');
		return `No processed ${archiveModeLabel()} forecast is valid at ${formatUtc(target)}${query ? ` for “${query}”` : ''}.${labels ? ` Nearest processed initializations: ${labels}.` : ''}`;
	}

	function archiveModelOrder(ids) {
		const definitions = [...OPERATIONAL_MODEL_ORDER, ...(state.manifest.models || []).map(model => model.id).filter(id => !OPERATIONAL_MODEL_ORDER.includes(id))];
		return [...ids].sort((a, b) => {
			const first = definitions.indexOf(a), second = definitions.indexOf(b);
			return (first < 0 ? 999 : first) - (second < 0 ? 999 : second) || a.localeCompare(b);
		});
	}

	function shortArchiveInitialization(value) {
		const date = new Date(value);
		if (!Number.isFinite(date.getTime())) return ['—', '—'];
		const day = new Intl.DateTimeFormat('en-GB', {timeZone: 'UTC', day: '2-digit', month: 'short'}).format(date);
		return [day, `${String(date.getUTCHours()).padStart(2, '0')}Z`];
	}

	function archiveRunMatrix(entries) {
		const target = archiveTargetTime();
		const maximumLead = Math.max(1, ...entries.map(entry => entryLeadAt(entry, target)).filter(Number.isFinite));
		const grouped = new Map();
		for (const entry of entries) {
			if (!grouped.has(entry.model)) grouped.set(entry.model, []);
			grouped.get(entry.model).push(entry);
		}
		const modelIds = archiveModelOrder(grouped.keys());
		const selected = state.archiveSelected.size;
		const groups = modelIds.map(modelId => {
			const model = modelDefinition(modelId);
			const modelColour = modelTrackColour(model.id, model.colour);
			const values = grouped.get(modelId).sort((a, b) => entryLeadAt(a, target) - entryLeadAt(b, target));
			const versions = [...new Set(values.map(entry => versionLabel(entry.model_version)).filter(Boolean))];
			const version = versions.length === 1 ? versions[0] : versions.length ? `${versions.length} versions at this valid time` : 'Version unavailable';
			const cells = values.map(entry => {
				const lead = entryLeadAt(entry, target);
				const key = `${entry.model}:${entry.cycle}`;
				const active = state.archiveSelected.has(key);
				const loading = state.archiveLoads.has(key);
				const cellColour = modelLeadColour(model.id, model.colour, lead, maximumLead);
				const initialization = shortArchiveInitialization(entry.cycle_utc);
				const names = (entry.verification_labels || []).join(', ');
				const status = ensembleStatus(model, entry, state.archivePayloads.get(key));
				const members = status ? `<small class="mla-archive-members${status.partial ? ' is-partial' : ''}">${esc(status.count)}${status.partial ? ' partial' : ''}</small>` : '';
				const title = [entry.model_label || entry.model, status?.label, versionLabel(entry.model_version), `initialized ${formatUtc(entry.cycle_utc)}`, `valid ${formatUtc(target)}`, `lead +${lead} h`, names].filter(Boolean).join(' · ');
				return `<button class="mla-forecast-matrix-cell${loading ? ' is-loading' : ''}" type="button" style="--model-colour:${esc(cellColour)}" data-forecast-archive-run="${esc(key)}" aria-pressed="${active}" aria-label="${esc(title)}" title="${esc(title)}"><strong>+${esc(String(lead).padStart(3, '0'))} h</strong><small>${esc(initialization[0])}<br>${esc(initialization[1])} init</small>${members}</button>`;
			}).join('');
			return `<section class="mla-forecast-matrix-group" style="--model-colour:${esc(modelColour)}"><div class="mla-forecast-matrix-model" title="${esc(version)}"><i aria-hidden="true"></i><span><strong>${esc(model.label)}</strong><small>${esc(version)}</small></span></div><div class="mla-forecast-matrix-cells">${cells}</div></section>`;
		}).join('');
		const available = entries.length;
		const era5Available = era5CatalogueAvailable(target);
		const era5Count = era5CatalogueTracksOnDay(target).length;
		const analysisTiles = Object.entries(ANALYSIS_TRACKS).map(([source, definition]) => {
			const sourceAvailable = source === 'era5' ? era5Available : nativeReanalysisAvailable(source, target);
			const availability = source === 'era5' ? 'Outside catalogue coverage' : reanalysisCoverageLabel(source);
			const title = sourceAvailable
				? `Show or hide all ${definition.label} tracks active on this UTC date`
				: `No ${definition.label} analysis is available on this date · ${availability}`;
			const detail = source === 'era5' ? `${era5Count} active system${era5Count === 1 ? '' : 's'}` : definition.detail;
			return `<button class="mla-forecast-era5-tile" type="button" style="--analysis-colour:${definition.colour}" data-forecast-analysis-source="${source}" aria-pressed="${state.analysisSources.has(source) && sourceAvailable}" title="${esc(title)}" ${sourceAvailable ? '' : 'disabled'}><strong>${esc(definition.label)}</strong><small>${sourceAvailable ? esc(detail) : esc(availability)}</small></button>`;
		}).join('');
		const summary = available
			? `${available} model–lead pair${available === 1 ? '' : 's'} available · ${selected} selected`
			: 'No model–lead pairs available';
		return `<div class="mla-forecast-matrix-layout">
			<div class="mla-forecast-matrix-toolbar"><span><strong>${esc(formatUtc(target))}</strong><small>${esc(summary)}</small></span><button class="mla-btn mla-btn-small mla-btn-quiet" type="button" data-forecast-archive-clear ${selected ? '' : 'hidden'}>Clear</button></div>
			<div class="mla-forecast-matrix-intro"><p>Members available / expected</p><aside class="mla-forecast-analysis-choice"><span class="mla-label">Analysis</span><div class="mla-forecast-analysis-tiles">${analysisTiles}</div></aside></div>
			<div class="mla-forecast-matrix-groups">${groups || `<p class="mla-forecast-matrix-no-match">${esc(noArchiveMatchMessage())}</p>`}</div>
		</div>`;
	}

	function defaultArchiveEntry(entries) {
		const preferred = ['ifs', 'aifs', 'aigfs', 'graphcast-ifs-noaa', 'graphcast-noaa', 'gfs', 'weathernext2', 'ifs-ens', 'aifs-ens', 'aigefs', 'gefs', 'mogreps-g', 'ukmo-global', 'gefs-control', 'tigge-ecmwf'];
		const target = archiveTargetTime();
		return [...entries].sort((a, b) => {
			const first = preferred.indexOf(a.model), second = preferred.indexOf(b.model);
			return (first < 0 ? 999 : first) - (second < 0 ? 999 : second) || entryLeadAt(a, target) - entryLeadAt(b, target);
		})[0] || null;
	}

	function populateArchive(loadFirst) {
		if (!state.archiveManifestLoaded) {
			notice('Opening the processed archive index…', 'loading', false);
			return;
		}
		ensureArchiveTarget();
		populateArchiveTimeControls();
		const entries = renderArchiveFilters(entriesAtArchiveTime());
		const target = archiveTargetTime();
		const targetChanged = target !== state.archiveTimelineTarget;
		state.archiveTimelineTarget = target;
		const maximumLead = Math.max(1, ...entries.map(entry => entryLeadAt(entry, target)).filter(Number.isFinite));
		state.archiveColourIndexes = new Map();
		const colourGroups = new Map();
		for (const entry of entries) {
			if (!colourGroups.has(entry.model)) colourGroups.set(entry.model, []);
			colourGroups.get(entry.model).push(entry);
		}
		for (const [modelId, values] of colourGroups) {
			const model = modelDefinition(modelId);
			for (const entry of values) state.archiveColourIndexes.set(
				payloadKey(entry.model, entry),
				modelLeadColour(model.id, model.colour, entryLeadAt(entry, target), maximumLead)
			);
		}
		const permitted = new Set(entries.map(entry => `${entry.model}:${entry.cycle}`));
		let selectionChanged = false;
		for (const key of [...state.archiveSelected]) if (!permitted.has(key)) {
			state.archiveSelected.delete(key);
			if (state.selectedSystem && state.selectedSystem.runKey === key) clearForecastSelection();
			selectionChanged = true;
		}
		if (selectionChanged) {
			const remaining = displayEntries();
			state.payload = remaining.length ? remaining[remaining.length - 1].payload : null;
			populateWeatherModels();
		}
		const results = $('#mlaForecastArchiveResults');
		results.innerHTML = archiveRunMatrix(entries);
		const selected = loadFirst && !state.archiveSelected.size ? defaultArchiveEntry(entries) : null;
		if (selected) loadArchive(selected);
		else if (!state.archiveSelected.size || targetChanged || selectionChanged) configureTimeline(!targetChanged, targetChanged ? target : undefined);
		if (!entries.length) {
			notice(noArchiveMatchMessage(), '', false);
			render();
		} else if (!state.archiveSelected.size && !selected) notice('', '', false);
		scheduleRender();
	}

	async function loadArchivePayload(entry) {
		const key = payloadKey(entry.model, entry);
		if (state.archivePayloads.has(key)) return state.archivePayloads.get(key);
		if (state.archiveLoads.has(key)) return state.archiveLoads.get(key);
		state.loading = true;
		notice(`Opening archived ${entry.model_label || entry.model} forecast…`, '', false);
		const promise = (async () => {
			const payload = await fetchEntryPayload(entry, true);
			state.archivePayloads.set(key, payload);
			return payload;
		})();
		state.archiveLoads.set(key, promise);
		try { return await promise; }
		finally { state.archiveLoads.delete(key); state.loading = state.archiveLoads.size > 0; }
	}

	async function ensureLatest(modelId, entry) {
		if (!entry) throw new Error(`${modelDefinition(modelId).label} is unavailable for ${state.initialization === 'latest' ? 'its latest cycle' : state.initialization}`);
		const key = payloadKey(modelId, entry);
		const cached = state.latestPayloads.get(key);
		if (cached && String(cached.cycle) === String(entry.cycle)) return cached;
		if (state.modelLoads.has(key)) return state.modelLoads.get(key);
		const promise = fetchEntryPayload(entry, true).then(payload => {
			state.latestPayloads.set(key, payload);
			return payload;
		}).finally(() => state.modelLoads.delete(key));
		state.modelLoads.set(key, promise);
		return promise;
	}

	function entryForRunKey(runKey) {
		if (state.mode === 'latest') {
			const item = requestedLatestRuns().find(value => payloadKey(value.model.id, value.entry) === runKey);
			return item && item.entry;
		}
		return archiveEntries().find(entry => payloadKey(entry.model, entry) === runKey) || null;
	}

	async function ensureFullPayload(runKey) {
		if (!runKey) return null;
		if (state.fullPayloads.has(runKey)) return state.fullPayloads.get(runKey);
		if (state.fullLoads.has(runKey)) return state.fullLoads.get(runKey);
		const entry = entryForRunKey(runKey);
		if (!entry || !entry.url) return null;
		const current = state.latestPayloads.get(runKey) || state.archivePayloads.get(runKey);
		if (current && current.weather) {
			state.fullPayloads.set(runKey, current);
			return current;
		}
		const promise = fetchEntryPayload(entry, false).then(payload => {
			state.fullPayloads.set(runKey, payload);
			return payload;
		}).finally(() => state.fullLoads.delete(runKey));
		state.fullLoads.set(runKey, promise);
		return promise;
	}

	async function loadWeatherForSelection() {
		if (state.weather === 'none' || !state.weatherModel) return;
		try {
			await ensureFullPayload(state.weatherModel);
		} catch (error) {
			notice(`Weather fields could not be loaded: ${error.message || error}`, 'flag', true);
		}
		populateWeatherModels();
	}

	async function loadSelectedModels() {
		const selected = requestedLatestRuns();
		if (!selected.length) {
			clearForecastSelection();
			notice('', '', false);
			populateWeatherModels();
			configureTimeline(false);
			return render();
		}
		state.loading = true;
		notice(`Opening ${selected.length} forecast run${selected.length === 1 ? '' : 's'}…`, '', false);
		const results = await Promise.allSettled(selected.map(item => ensureLatest(item.model.id, item.entry)));
		state.loading = false;
		const failures = results.filter(result => result.status === 'rejected');
		const loaded = latestEntries().filter(item => item.payload);
		updateLatestMemberCounts();
		if (state.requestedSystem && loaded.some(item => item.runKey === state.requestedSystem.runKey && (item.payload.systems || []).some(system => system.id === state.requestedSystem.systemId))) {
			state.selectedSystem = state.requestedSystem;
		}
		state.requestedSystem = null;
		if (state.selectedSystem && !loaded.some(item => item.runKey === state.selectedSystem.runKey && (item.payload.systems || []).some(system => system.id === state.selectedSystem.systemId))) clearForecastSelection();
		populateWeatherModels();
		configureTimeline(true);
		if (!loaded.length) notice(`Selected forecasts could not be loaded${failures[0] ? `: ${failures[0].reason.message || failures[0].reason}` : '.'}`, 'flag', true);
		else if (failures.length) notice(`${failures.length} selected forecast run${failures.length === 1 ? '' : 's'} could not be loaded.`, 'flag', false);
		else notice('', '', false);
		await render();
	}

	function loadArchive(entry) {
		return loadArchiveRuns(entry ? [entry] : []);
	}

	async function loadArchiveRuns(entries) {
		const pending = entries.filter(entry => !state.archiveSelected.has(payloadKey(entry.model, entry)));
		if (!pending.length) return;
		const hadRuns = state.archiveSelected.size > 0;
		for (const entry of pending) state.archiveSelected.add(payloadKey(entry.model, entry));
		state.archiveEntry = pending[pending.length - 1];
		if (state.requestedSystem) state.selectedSystem = null;
		else clearForecastSelection();
		if (pending.some(entry => modelDefinition(entry.model).kind === 'ensemble')) setShowMembers(true);
		populateArchive(false);
		const results = await Promise.allSettled(pending.map(loadArchivePayload));
		if (state.mode !== 'archive') return;
		const errors = [];
		let current = false;
		results.forEach((result, index) => {
			const key = payloadKey(pending[index].model, pending[index]);
			if (!state.archiveSelected.has(key)) return;
			current = true;
			if (result.status === 'fulfilled') state.payload = result.value;
			else {
				state.archiveSelected.delete(key);
				errors.push(result.reason);
			}
		});
		if (!current) {
			if (!state.archiveLoads.size) populateArchive(false);
			return;
		}
		configureTimeline(hadRuns, archiveTargetTime());
		populateArchive(false);
		populateWeatherModels();
		if (errors.length) notice(`${errors.length} forecast run${errors.length === 1 ? '' : 's'} could not load. ${errors[0]?.message || errors[0]}`, 'flag', true);
		else notice('', '', false);
		await render();
	}

	function removeArchiveRun(key) {
		if (!key || !state.archiveSelected.has(key)) return;
		state.archiveSelected.delete(key);
		state.archiveEntry = null;
		if (state.selectedSystem && state.selectedSystem.runKey === key) clearForecastSelection();
		const remaining = displayEntries();
		state.payload = remaining.length ? remaining[remaining.length - 1].payload : null;
		configureTimeline(Boolean(remaining.length), archiveTargetTime());
		populateArchive(false);
		populateWeatherModels();
		notice('', '', false);
		render();
	}

	function clearArchiveRuns() {
		state.archiveSelected.clear();
		state.archiveEntry = null;
		state.payload = null;
		clearForecastSelection();
		configureTimeline(false);
		populateArchive(false);
		populateWeatherModels();
		notice('', '', false);
		render();
	}

	async function restoreArchiveSelection() {
		const requested = state.requestedArchiveRuns;
		if (!requested || !requested.size) {
			state.requestedArchiveRuns = null;
			populateArchive(requested == null);
			return;
		}
		const available = new Map(filteredArchive().map(entry => [payloadKey(entry.model, entry), entry]));
		const entries = [...requested].map(key => available.get(key)).filter(Boolean);
		if (!entries.length) {
			state.requestedArchiveRuns = null;
			state.requestedSystem = null;
			populateArchive(true);
			return;
		}
		await loadArchiveRuns(entries);
		state.requestedArchiveRuns = null;
		if (state.requestedSystem && displayEntries().some(item => item.runKey === state.requestedSystem.runKey && (item.payload.systems || []).some(system => system.id === state.requestedSystem.systemId))) {
			state.selectedSystem = state.requestedSystem;
		}
		state.requestedSystem = null;
		configureTimeline(true, archiveTargetTime());
		await render();
	}

	async function resetArchive() {
		state.archiveModels.clear();
		state.archiveCycle = '';
		state.archiveDate = DEFAULT_ARCHIVE_DATE;
		state.archiveHour = '00';
		state.archiveMonth = DEFAULT_ARCHIVE_DATE.slice(0, 7);
		state.archiveEntry = null;
		state.archiveSelected.clear();
		state.payload = null;
		clearForecastSelection();
		state.requestedArchiveRuns = null;
		state.requestedSystem = null;
		state.requestedValidTime = null;
		state.isolateSystem = false;
		state.analysisSources = new Set(['era5']);
		state.weather = 'none';
		state.weatherModel = '';
		state.leadIndex = 0;
		state.mapZoom = DEFAULT_MAP.zoom;
		state.mapCenterLon = DEFAULT_MAP.longitude;
		state.mapCenterLat = DEFAULT_MAP.latitude;
		$('#mlaForecastArchiveSearch').value = '';
		$('#mlaForecastArchiveDate').value = state.archiveDate;
		$('#mlaForecastArchiveHour').value = state.archiveHour;
		persistPreferences();
		populateWeatherModels();
		populateArchiveTimeControls();
		populateArchive(true);
	}

	function modelDefinition(id) {
		const model = (state.manifest.models || []).find(item => item.id === id);
		if (model) return {...model, colour: modelTrackColour(id, model.colour)};
		const archived = [...(state.manifest.archive || []), ...(state.manifest.tigge_archive || [])].find(item => item.model === id);
		return {id, label: archived && archived.model_label || id, colour: modelTrackColour(id)};
	}

	function currentValidTime() {
		return state.timelineTimes[state.leadIndex] || null;
	}

	function reanalysisCoverageLabel(source) {
		const definition = reanalysisManifest && reanalysisManifest.sources[source];
		if (!definition || definition.status !== 'ready') return 'Processing';
		const native = definition.native_tracks;
		if (!native || !native.start_month || !native.end_month) return 'No source-native tracks';
		const label = month => {
			const value = String(month);
			const time = Date.UTC(Number(value.slice(0, 4)), Number(value.slice(4, 6)) - 1, 1);
			return Number.isFinite(time) ? new Intl.DateTimeFormat('en-GB', {timeZone: 'UTC', month: 'short', year: 'numeric'}).format(time) : value;
		};
		return native.start_month === native.end_month ? `${label(native.start_month)} only` : `${label(native.start_month)}–${label(native.end_month)}`;
	}

	function analysisOnlyTimeline(target) {
		if (state.mode === 'latest' || !Number.isFinite(target)) return [];
		const available = (
			state.analysisSources.has('era5') && era5CatalogueAvailable(target)
		) || ALTERNATIVE_ANALYSIS_KEYS.some(source => state.analysisSources.has(source) && nativeReanalysisAvailable(source, target));
		if (!available) return [];
		const day = new Date(target);
		const midnight = Date.UTC(day.getUTCFullYear(), day.getUTCMonth(), day.getUTCDate());
		return [0, 6, 12, 18].map(hour => midnight + hour * 3600000);
	}

	function configureTimeline(preserve, preferredTime) {
		const slider = $('#mlaForecastLead');
		const previous = Number.isFinite(state.requestedValidTime)
			? state.requestedValidTime
			: Number.isFinite(preferredTime) ? preferredTime : preserve ? currentValidTime() : null;
		const times = new Set();
		for (const {payload} of displayEntries()) for (const value of payload.valid_times || []) {
			const stamp = new Date(value).getTime();
			if (Number.isFinite(stamp)) times.add(stamp);
		}
		if (!times.size) for (const stamp of analysisOnlyTimeline(archiveTargetTime())) times.add(stamp);
		state.timelineTimes = [...times].sort((a, b) => a - b);
		if (previous != null && state.timelineTimes.length && previous >= state.timelineTimes[0] && previous <= state.timelineTimes[state.timelineTimes.length - 1]) {
			let nearest = 0;
			for (let index = 1; index < state.timelineTimes.length; index++) if (Math.abs(state.timelineTimes[index] - previous) < Math.abs(state.timelineTimes[nearest] - previous)) nearest = index;
			state.leadIndex = nearest;
			if (Number.isFinite(state.requestedValidTime)) state.requestedValidTime = null;
		} else if (state.timelineTimes.length) {
			const sharedStart = Math.max(...displayEntries().map(item => new Date(item.payload.cycle_utc).getTime()).filter(Number.isFinite));
			const firstShared = state.timelineTimes.findIndex(value => value >= sharedStart);
			state.leadIndex = firstShared >= 0 ? firstShared : 0;
		} else state.leadIndex = 0;
		slider.min = 0;
		slider.max = Math.max(0, state.timelineTimes.length - 1);
		slider.value = state.leadIndex;
		updateTimeLabel();
	}

	function stepForPayload(payload) {
		const valid = currentValidTime();
		if (valid == null || !payload) return 0;
		return Math.round((valid - new Date(payload.cycle_utc).getTime()) / 3600000);
	}

	function frameForPayload(payload) {
		const valid = currentValidTime();
		if (valid == null || !payload || !(payload.valid_times || []).length) return -1;
		let nearest = 0;
		for (let index = 1; index < payload.valid_times.length; index++) if (Math.abs(new Date(payload.valid_times[index]).getTime() - valid) < Math.abs(new Date(payload.valid_times[nearest]).getTime() - valid)) nearest = index;
		return Math.abs(new Date(payload.valid_times[nearest]).getTime() - valid) <= 3.1 * 3600000 ? nearest : -1;
	}

	function updateTimeLabel() {
		const valid = currentValidTime();
		if (valid == null) { $('#mlaForecastTime').textContent = '—'; return; }
		if (!displayEntries().length) {
			$('#mlaForecastTime').textContent = `Analysis · ${formatUtc(valid)}`;
			return;
		}
		const leads = displayEntries().map(item => ({value: stepForPayload(item.payload), horizon: itemHorizon(item.payload)})).filter(item => item.value >= 0 && item.value <= item.horizon).map(item => item.value);
		const range = leads.length && Math.min(...leads) === Math.max(...leads)
			? `+${String(leads[0]).padStart(3, '0')} h`
			: leads.length ? `leads +${Math.min(...leads)}–+${Math.max(...leads)} h` : 'outside model range';
		$('#mlaForecastTime').textContent = `${range} · ${formatUtc(valid)}`;
	}

	function itemHorizon(payload) {
		return payload ? Number(payload.horizon_hours || Math.max(...(payload.steps || [0]))) : 0;
	}

	async function initialise(force) {
		if (state.loading) return;
		if (state.initialised && !force) { resizeAndRender(); return; }
		if (force) state.fullFailures.clear();
		state.loading = true;
		notice(state.mode === 'archive' ? 'Opening forecast archive index and map geography…' : 'Opening forecast manifest and map geography…', 'loading', false);
		try {
			const [latestManifest, archiveManifest, geo, boundary] = await Promise.all([
				fetchManifest(), state.mode === 'archive' ? fetchArchiveManifest() : null,
				loadGeography(), loadBoundary()
			]);
			state.manifest = archiveManifest ? {...latestManifest, ...archiveManifest} : latestManifest;
			state.geo = geo;
			state.boundary = boundary;
			state.archiveManifestLoaded = Boolean(archiveManifest) || Array.isArray(state.manifest.archive) || Array.isArray(state.manifest.tigge_archive);
			state.archiveEntriesCache = null;
			state.archiveStarts = null;
			state.archiveAvailability = null;
			state.initialised = true;
			buildModelControls();
			void initialiseReanalysisTracks();
			if (state.mode !== 'latest') {
				await ensureArchiveManifest();
				populateArchiveTimeControls();
				renderAvailability();
				state.loading = false;
				await restoreArchiveSelection();
			} else {
				state.loading = false;
				loadSelectedModels();
			}
		} catch (error) {
			state.loading = false;
			notice(`Forecast service is unavailable: ${error.message || error}`, 'flag', true);
			render();
		}
	}

	function syncModeControls() {
		const mode = state.mode;
		$('#mlaForecastModeLatest').setAttribute('aria-pressed', String(mode === 'latest'));
		$('#mlaForecastModeArchive').setAttribute('aria-pressed', String(mode === 'archive'));
		$('#mlaForecastLayout').dataset.mode = mode;
		$('#mlaForecastLiveControls').hidden = mode !== 'latest';
		$('#mlaForecastArchiveControls').hidden = mode === 'latest';
		$('#mlaForecastArchiveSidebar').hidden = mode === 'latest';
		$('#mlaForecastArchiveSearchLabel').textContent = 'Storm or valid time';
		$('#mlaForecastArchiveWeatherField').hidden = mode !== 'archive';
		$('#mlaForecastArchiveWeatherSourceField').hidden = mode !== 'archive';
		$('#mlaForecastArchiveMembersLabel').hidden = mode !== 'archive';
		$('#mlaForecastArchiveReset').hidden = mode !== 'archive';
	}

	function setMode(mode) {
		if (mode === 'tigge') mode = 'archive';
		const changed = state.mode !== mode;
		state.mode = mode;
		clearForecastHover(false);
		syncModeControls();
		persistPreferences();
		if (!state.initialised) { if (!panel.hidden) initialise(); return; }
		if (!changed) { resizeAndRender(); return; }
		state.payload = null;
		clearForecastSelection();
		state.archiveEntry = null;
		state.archiveSelected.clear();
		$('#mlaForecastArchiveDate').value = state.archiveDate;
		$('#mlaForecastArchiveHour').value = state.archiveHour;
		render();
		if (mode !== 'latest') {
			state.weather = 'none';
			populateWeatherModels();
			state.loading = true;
			notice('Opening the processed archive index…', 'loading', false);
			ensureArchiveManifest().then(() => {
				state.loading = false;
				if (state.mode === 'latest') return;
				populateArchiveTimeControls();
				renderAvailability();
				populateArchive(true);
			}).catch(error => {
				state.loading = false;
				if (state.mode === 'latest') return;
				notice(`Forecast archive is unavailable: ${error.message || error}`, 'flag', true);
			});
		} else {
			renderAvailability();
			state.weather = $('#mlaForecastWeather').value;
			populateWeatherModels();
			loadSelectedModels();
		}
	}

	function projection(width, height) {
		const padding = 24;
		const baseScale = Math.min((width - 2 * padding) / (DOMAIN.east - DOMAIN.west), (height - 2 * padding) / (DOMAIN.north - DOMAIN.south));
		const scale = baseScale * state.mapZoom;
		return {
			project(lat, lon) { return [width / 2 + (lon - state.mapCenterLon) * scale, height / 2 - (lat - state.mapCenterLat) * scale]; },
			invert(x, y) { return [state.mapCenterLat - (y - height / 2) / scale, state.mapCenterLon + (x - width / 2) / scale]; },
			viewBounds: {
				west: state.mapCenterLon - width / (2 * scale), east: state.mapCenterLon + width / (2 * scale),
				south: state.mapCenterLat - height / (2 * scale), north: state.mapCenterLat + height / (2 * scale)
			},
			scale
		};
	}

	function constrainMapView(width, height) {
		const padding = 24;
		const scale = Math.min((width - 2 * padding) / (DOMAIN.east - DOMAIN.west), (height - 2 * padding) / (DOMAIN.north - DOMAIN.south)) * state.mapZoom;
		const halfLongitude = width / (2 * scale);
		const halfLatitude = height / (2 * scale);
		const middleLongitude = (DOMAIN.west + DOMAIN.east) / 2;
		const middleLatitude = (DOMAIN.south + DOMAIN.north) / 2;
		state.mapCenterLon = halfLongitude * 2 >= DOMAIN.east - DOMAIN.west ? middleLongitude : clamp(state.mapCenterLon, DOMAIN.west + halfLongitude, DOMAIN.east - halfLongitude);
		state.mapCenterLat = halfLatitude * 2 >= DOMAIN.north - DOMAIN.south ? middleLatitude : clamp(state.mapCenterLat, DOMAIN.south + halfLatitude, DOMAIN.north - halfLatitude);
	}

	function setMapZoom(value, x, y) {
		const canvas = $('#mlaForecastTracks');
		const rectangle = canvas.getBoundingClientRect();
		const before = projection(rectangle.width, rectangle.height);
		const pointX = x == null ? rectangle.width / 2 : x;
		const pointY = y == null ? rectangle.height / 2 : y;
		const geographical = before.invert(pointX, pointY);
		state.mapZoom = clamp(value, 1, 14);
		const after = projection(rectangle.width, rectangle.height);
		const current = after.invert(pointX, pointY);
		state.mapCenterLat += geographical[0] - current[0];
		state.mapCenterLon += geographical[1] - current[1];
		constrainMapView(rectangle.width, rectangle.height);
		$('#mlaForecastMapStack').dataset.zoom = state.mapZoom.toFixed(3);
		scheduleRender();
	}

	function resetMapView() {
		state.mapZoom = DEFAULT_MAP.zoom;
		state.mapCenterLon = DEFAULT_MAP.longitude;
		state.mapCenterLat = DEFAULT_MAP.latitude;
		$('#mlaForecastMapStack').dataset.zoom = DEFAULT_MAP.zoom.toFixed(3);
		scheduleRender();
	}

	function canvasContext(id) {
		const canvas = $(id);
		const rectangle = canvas.getBoundingClientRect();
		const width = Math.max(1, rectangle.width);
		const height = Math.max(1, rectangle.height);
		const ratio = Math.min(2, window.devicePixelRatio || 1);
		if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
			canvas.width = Math.round(width * ratio);
			canvas.height = Math.round(height * ratio);
		}
		const context = canvas.getContext('2d');
		context.setTransform(ratio, 0, 0, ratio, 0, 0);
		context.clearRect(0, 0, width, height);
		return {canvas, context, width, height, projection: projection(width, height)};
	}

	function ringPath(context, project, rings) {
		for (const ring of rings || []) {
			if (!ring || ring.length < 2) continue;
			ring.forEach((point, index) => {
				const [x, y] = project(point[1], point[0]);
				if (!index) context.moveTo(x, y); else context.lineTo(x, y);
			});
			context.closePath();
		}
	}

	function drawBase() {
		const {context, width, height, projection: map} = canvasContext('#mlaForecastBase');
		context.fillStyle = getComputedStyle(root).getPropertyValue('--mla-sea').trim() || '#e7eee7';
		context.fillRect(0, 0, width, height);
		if (!state.geo) return;
		context.beginPath(); ringPath(context, map.project, state.geo.land);
		context.fillStyle = getComputedStyle(root).getPropertyValue('--mla-land').trim() || '#f3e6c8';
		context.fill('evenodd');
		context.strokeStyle = 'rgba(40,33,25,.28)'; context.lineWidth = .8; context.stroke();
		if (state.boundary) {
			context.beginPath(); ringPath(context, map.project, state.boundary.rings);
			context.fillStyle = getComputedStyle(root).getPropertyValue('--mla-land').trim() || '#f3e6c8';
			context.fill('evenodd');
		}
		const borders = state.boundary ? state.boundary.borders_elsewhere : state.geo.borders;
		for (const border of borders || []) {
			if (!border.p || border.p.length < 2) continue;
			context.beginPath();
			border.p.forEach((point, index) => { const xy = map.project(point[1], point[0]); if (!index) context.moveTo(...xy); else context.lineTo(...xy); });
			context.setLineDash(border.c === 1 ? [4, 3] : []);
			context.strokeStyle = 'rgba(40,33,25,.34)'; context.lineWidth = .7; context.stroke();
		}
		context.setLineDash([]);
		for (const geometry of state.geo.states || []) {
			context.beginPath(); ringPath(context, map.project, geometry.rings);
			context.strokeStyle = 'rgba(40,33,25,.17)'; context.lineWidth = .55; context.stroke();
		}
	}

	function drawAnnotations(target) {
		const {context, width, height, projection: map} = target;
		const northwest = map.project(DOMAIN.north, DOMAIN.west);
		const southeast = map.project(DOMAIN.south, DOMAIN.east);
		const left = clamp(Math.min(northwest[0], southeast[0]), 0, width);
		const right = clamp(Math.max(northwest[0], southeast[0]), 0, width);
		const top = clamp(Math.min(northwest[1], southeast[1]), 0, height);
		const bottom = clamp(Math.max(northwest[1], southeast[1]), 0, height);
		context.save();
		context.beginPath(); context.rect(left, top, Math.max(0, right - left), Math.max(0, bottom - top)); context.clip();
		context.strokeStyle = 'rgba(40,33,25,.16)'; context.lineWidth = .7;
		for (let lon = 50; lon <= 120; lon += 10) {
			const first = map.project(DOMAIN.south, lon), second = map.project(DOMAIN.north, lon);
			context.beginPath(); context.moveTo(...first); context.lineTo(...second); context.stroke();
		}
		for (let lat = -10; lat <= 40; lat += 10) {
			const first = map.project(lat, DOMAIN.west), second = map.project(lat, DOMAIN.east);
			context.beginPath(); context.moveTo(...first); context.lineTo(...second); context.stroke();
		}
		context.restore();
		context.save();
		context.font = '11px "effra", Effra, Arial, sans-serif';
		context.textBaseline = 'top'; context.lineJoin = 'round'; context.lineWidth = 3;
		context.strokeStyle = 'rgba(255,253,246,.94)'; context.fillStyle = 'rgba(40,33,25,.68)';
		const longitudeY = clamp(top + 4, 4, height - 16);
		for (let lon = 50; lon <= 120; lon += 10) {
			const x = map.project(DOMAIN.north, lon)[0];
			if (x < 4 || x > width - 34) continue;
			const label = `${lon}°E`;
			context.strokeText(label, x + 3, longitudeY); context.fillText(label, x + 3, longitudeY);
		}
		context.textBaseline = 'bottom';
		const latitudeX = clamp(left + 4, 4, width - 34);
		for (let lat = -10; lat <= 40; lat += 10) {
			const y = map.project(lat, DOMAIN.west)[1];
			if (y < 14 || y > height - 3) continue;
			const label = `${lat}°`;
			context.strokeText(label, latitudeX, y - 2); context.fillText(label, latitudeX, y - 2);
		}
		context.restore();
	}

	function hexRgb(value) {
		const text = value.replace('#', '');
		return [parseInt(text.slice(0, 2), 16), parseInt(text.slice(2, 4), 16), parseInt(text.slice(4, 6), 16)];
	}

	function paletteColour(value, palette) {
		const position = Math.max(0, Math.min(1, value)) * (palette.length - 1);
		const index = Math.min(palette.length - 2, Math.floor(position));
		const weight = position - index;
		const first = hexRgb(palette[index]), second = hexRgb(palette[index + 1]);
		return first.map((channel, i) => Math.round(channel * (1 - weight) + second[i] * weight));
	}

	async function decodeWeather(payload, name) {
		if (!payload || !payload.weather || !payload.weather[name]) return null;
		const key = `${payload.model.id}:${payload.cycle}:${name}`;
		if (state.weatherCache.has(key)) return state.weatherCache.get(key);
		const field = payload.weather[name];
		const binary = atob(field.data);
		const bytes = new Uint8Array(binary.length);
		for (let index = 0; index < binary.length; index++) bytes[index] = binary.charCodeAt(index);
		const stream = new Blob([bytes]).stream().pipeThrough(new DecompressionStream('gzip'));
		const decoded = new Uint8Array(await new Response(stream).arrayBuffer());
		const value = {field, decoded};
		state.weatherCache.set(key, value);
		return value;
	}

	async function drawWeather() {
		const target = canvasContext('#mlaForecastWeatherMap');
		if (state.weather === 'none') return;
		const weatherEntry = displayEntries().find(item => item.runKey === state.weatherModel);
		const payload = weatherEntry && weatherEntry.payload;
		if (!payload) return;
		const record = await decodeWeather(payload, state.weather);
		if (!record) return;
		const [frames, ny, nx] = record.field.shape;
		const frame = frameForPayload(payload);
		if (frame < 0 || frame >= frames) return;
		const image = document.createElement('canvas');
		image.width = nx; image.height = ny;
		const imageContext = image.getContext('2d');
		const pixels = imageContext.createImageData(nx, ny);
		const palettes = state.weather === 'vorticity'
			? ['#d8eff7', '#83c7dc', '#3b91bd', '#5967a9', '#b3446c', '#7b183c']
			: ['#e5f7d0', '#72d68c', '#18b4a8', '#2b83ba', '#8f57b5', '#ed5a72', '#ffb23f', '#a92a32'];
		for (let y = 0; y < ny; y++) {
			for (let x = 0; x < nx; x++) {
				const sourceY = ny - 1 - y;
				const encoded = record.decoded[frame * ny * nx + sourceY * nx + x];
				const value = encoded * Number(record.field.scale) + Number(record.field.offset || 0);
				const maximum = state.weather === 'vorticity' ? 20 : 100;
				const normal = Math.max(0, Math.min(1, value / maximum));
				const colour = paletteColour(Math.pow(normal, .62), palettes);
				const offset = (y * nx + x) * 4;
				pixels.data[offset] = colour[0]; pixels.data[offset + 1] = colour[1]; pixels.data[offset + 2] = colour[2];
				pixels.data[offset + 3] = value <= 0 ? 0 : Math.round(35 + 190 * Math.pow(normal, .42));
			}
		}
		imageContext.putImageData(pixels, 0, 0);
		const grid = payload.grid;
		const northwest = target.projection.project(grid.north, grid.west);
		const southeast = target.projection.project(grid.south, grid.east);
		target.context.imageSmoothingEnabled = false;
		target.context.save();
		target.context.beginPath();
		target.context.rect(
			Math.min(northwest[0], southeast[0]), Math.min(northwest[1], southeast[1]),
			Math.abs(southeast[0] - northwest[0]), Math.abs(southeast[1] - northwest[1])
		);
		target.context.clip();
		target.context.drawImage(image, northwest[0], northwest[1], southeast[0] - northwest[0], southeast[1] - northwest[1]);
		target.context.restore();
		$('#mlaForecastWeatherKey').hidden = false;
		$('#mlaForecastWeatherMaximum').textContent = state.weather === 'vorticity' ? '20 × 10⁻⁵ s⁻¹' : '100 mm';
	}

	function tracksForSystem(payload, system) {
		if (!payload) return [];
		const ids = new Set(system.track_ids || []);
		return (payload.tracks || []).filter(track => ids.has(track.id));
	}

	// Map contract: thick ensemble paths require >1/3 of the full run's
	// members at each lead. Thin member paths preserve low-support guidance.
	// Keep reference geometry separate so hiding a mean never hides a system
	// from selection, cycle matching, or its evolution charts.
	function ensembleMeanMinimum(payload) {
		if (payload.model.kind !== 'ensemble') return 1;
		const members = payload.members || {};
		const total = Math.max(Number(members.expected) || 0, Number(members.available) || 0, (members.ids || []).length);
		return total > 0 ? Math.floor(total / 3) + 1 : Infinity;
	}

	function splitPlotPath(points, include = () => true, checkMeanSpeed = false) {
		let cadence = Infinity;
		for (let index = 1; index < points.length; index++) {
			const gap = Number(points[index][0]) - Number(points[index - 1][0]);
			if (gap > 0) cadence = Math.min(cadence, gap);
		}
		const paths = [];
		let current = [];
		for (let index = 0; index < points.length; index++) {
			const point = points[index];
			if (!include(point, index)) {
				if (current.length) paths.push(current);
				current = [];
				continue;
			}
			const previous = current[current.length - 1];
			const gap = previous ? Number(point[0]) - Number(previous[0]) : 0;
			if (previous && (gap > cadence + .01 || (checkMeanSpeed && haversineKm(previous[1], previous[2], point[1], point[2]) > 150 * gap))) {
				paths.push(current);
				current = [];
			}
			current.push(point);
		}
		if (current.length) paths.push(current);
		return paths;
	}

	function systemMeanGeometry(payload, system) {
		if (!payload || !system) return {reference: [], mean: [], meanPaths: []};
		let cache = meanTrackCaches.get(payload);
		if (!cache) { cache = new Map(); meanTrackCaches.set(payload, cache); }
		if (cache.has(system.id)) return cache.get(system.id);
		const tracks = tracksForSystem(payload, system);
		const byStep = new Map();
		for (const track of tracks) for (const point of track.points) {
			const step = Number(point[0]), member = String(track.member || track.id);
			if (!byStep.has(step)) byStep.set(step, new Map());
			const members = byStep.get(step);
			if (!members.has(member)) members.set(member, []);
			members.get(member).push(point);
		}
		const all = [...byStep.entries()].sort((a, b) => a[0] - b[0]).map(([step, members]) => {
			// A member with two branches still contributes only one vote and
			// one member-weighted centre; track count is not ensemble support.
			const centres = [...members.values()].map(points => [
				points.reduce((sum, point) => sum + Number(point[1]), 0) / points.length,
				points.reduce((sum, point) => sum + Number(point[2]), 0) / points.length
			]);
			return [step, centres.reduce((sum, point) => sum + point[0], 0) / centres.length,
				centres.reduce((sum, point) => sum + point[1], 0) / centres.length, members.size];
		});
		const referenceMinimum = Math.max(1, Math.ceil((system.member_count || tracks.length) * .2));
		const minimum = ensembleMeanMinimum(payload);
		const meanPaths = splitPlotPath(all, point => point[3] >= minimum, payload.model.kind === 'ensemble');
		const result = {reference: all.filter(point => point[3] >= referenceMinimum), mean: meanPaths.flat(), meanPaths};
		cache.set(system.id, result);
		return result;
	}

	function systemReferenceTrack(payload, system) { return systemMeanGeometry(payload, system).reference; }
	function meanTrack(payload, system) { return systemMeanGeometry(payload, system).mean; }

	function forecastMapPaths(payload, system) {
		const geometry = systemMeanGeometry(payload, system);
		if (!geometry.mapPaths) geometry.mapPaths = new Map();
		if (geometry.mapPaths.has(state.showMembers)) return geometry.mapPaths.get(state.showMembers);
		const supported = new Set(geometry.mean.map(point => Number(point[0])));
		const memberPaths = payload.model.kind === 'ensemble' ? tracksForSystem(payload, system).flatMap(track =>
			splitPlotPath(track.points, (point, index) => state.showMembers ||
				[track.points[index - 1], point, track.points[index + 1]].some(value => value && !supported.has(Number(value[0]))))
		) : [];
		const result = {mean: geometry.mean, meanPaths: geometry.meanPaths, memberPaths};
		geometry.mapPaths.set(state.showMembers, result);
		return result;
	}

	function drawMemberMarkers(target, paths, current, selected) {
		for (const points of paths.memberPaths) {
			const point = points.find(value => Math.abs(Number(value[0]) - current) < .01);
			if (!point) continue;
			const xy = target.projection.project(point[2], point[1]);
			target.context.beginPath(); target.context.arc(xy[0], xy[1], selected ? 2.6 : 1.8, 0, Math.PI * 2);
			target.context.fill();
		}
	}

	function haversineKm(longitudeA, latitudeA, longitudeB, latitudeB) {
		const radians = value => Number(value) * Math.PI / 180;
		const latitudeDelta = radians(latitudeB - latitudeA);
		const longitudeDelta = radians(longitudeB - longitudeA);
		const value = Math.sin(latitudeDelta / 2) ** 2 + Math.cos(radians(latitudeA)) * Math.cos(radians(latitudeB)) * Math.sin(longitudeDelta / 2) ** 2;
		return 6371.0088 * 2 * Math.atan2(Math.sqrt(value), Math.sqrt(Math.max(0, 1 - value)));
	}

	function systemItemKey(item) {
		return `${item.runKey}:${item.system.id}`;
	}

	function runKeyFromSystemKey(key) {
		const separator = String(key || '').lastIndexOf(':');
		return separator > 0 ? String(key).slice(0, separator) : '';
	}

	function systemKeyToken(key) {
		const separator = String(key || '').lastIndexOf(':');
		return separator > 0 ? `${String(key).slice(0, separator)}~${String(key).slice(separator + 1)}` : '';
	}

	function systemKeyFromToken(token) {
		const separator = String(token || '').lastIndexOf('~');
		return separator > 0 && separator < String(token).length - 1
			? `${String(token).slice(0, separator)}:${String(token).slice(separator + 1)}`
			: '';
	}

	function clearForecastSelection() {
		state.selectedSystem = null;
		state.selectedGroupKeys.clear();
		state.isolateSystem = false;
		state.hoveredSystemKey = '';
	}

	function focusForecastGroup(group, anchor) {
		if (!group || !group.items || !group.items.length) return false;
		const selected = anchor || group.items.find(item => systemTimeline(item).points.some(point => Math.abs(point.time - currentValidTime()) <= 1.1 * 3600000)) || group.items[0];
		state.selectedSystem = {runKey: selected.runKey, systemId: selected.system.id};
		state.selectedGroupKeys = new Set(group.items.map(systemItemKey));
		state.isolateSystem = true;
		if (state.mode === 'archive') state.verificationView = 'selected';
		state.hoveredSystemKey = '';
		return true;
	}

	function systemTimeline(item) {
		let cache = systemTimelineCaches.get(item.payload);
		if (!cache) { cache = new Map(); systemTimelineCaches.set(item.payload, cache); }
		if (cache.has(item.system.id)) return cache.get(item.system.id);
		const cycle = new Date(item.payload.cycle_utc).getTime();
		const points = systemReferenceTrack(item.payload, item.system).map(point => ({
			time: cycle + Number(point[0]) * 3600000,
			step: Number(point[0]), longitude: Number(point[1]), latitude: Number(point[2])
		}));
		const output = {points, byTime: new Map(points.map(point => [point.time, point]))};
		cache.set(item.system.id, output);
		return output;
	}

	function systemMatchScore(first, second) {
		const firstTimeline = systemTimeline(first), secondTimeline = systemTimeline(second);
		const shorter = firstTimeline.points.length <= secondTimeline.points.length ? firstTimeline : secondTimeline;
		const longer = shorter === firstTimeline ? secondTimeline : firstTimeline;
		const matches = [];
		for (const point of shorter.points) {
			if (point.time % (6 * 3600000) !== 0) continue;
			const counterpart = longer.byTime.get(point.time);
			if (counterpart) matches.push({
				time: point.time,
				distance: haversineKm(point.longitude, point.latitude, counterpart.longitude, counterpart.latitude)
			});
		}
		// Establish physical-system identity from the first 72 hours that both
		// runs represent. Long-range divergence is exactly what this comparison
		// is intended to reveal and must not split one storm into model-specific
		// evolution panels.
		const firstCommon = matches.length ? matches[0].time : NaN;
		const windowEnd = firstCommon + 72 * 3600000;
		const windowMatches = matches.filter(item => item.time <= windowEnd);
		const distances = windowMatches.map(item => item.distance);
		if (distances.length < 2) return Infinity;
		distances.sort((a, b) => a - b);
		const median = distances[Math.floor(distances.length / 2)];
		const mean = distances.reduce((sum, value) => sum + value, 0) / distances.length;
		const lastCommon = windowMatches[windowMatches.length - 1].time;
		const available = Math.max(2, Math.floor((lastCommon - firstCommon) / (6 * 3600000)) + 1);
		const coveragePenalty = 140 * (1 - Math.min(1, distances.length / available));
		return .72 * median + .28 * mean + coveragePenalty;
	}

	function decorateForecastGroup(group, current) {
		group.items.sort((a, b) => a.model.label.localeCompare(b.model.label) || String(b.payload.cycle).localeCompare(String(a.payload.cycle)));
		group.key = group.items.map(systemItemKey).sort().join('|');
		group.active = group.items.filter(item => {
			if (!Number.isFinite(current)) return false;
			const timeline = systemTimeline(item);
			return timeline.points.some(point => Math.abs(point.time - current) <= 1.1 * 3600000);
		}).length;
		group.models = new Set(group.items.map(item => item.model.id)).size;
		group.members = group.items.reduce((sum, item) => sum + Number(item.system.member_count || 1), 0);
		return group;
	}

	function forecastSystemGroups() {
		const current = currentValidTime();
		const items = displayEntries().flatMap(entry => (entry.payload.systems || []).map(system => ({...entry, system})));
		const cacheKey = items.map(item => `${systemItemKey(item)}:${item.payload.payload_variant || 'full'}`).sort().join('|');
		let groups = state.systemGroupsCacheKey === cacheKey ? state.systemGroupsCache : null;
		if (!groups) {
			items.sort((a, b) => Number(b.system.member_count || 1) - Number(a.system.member_count || 1) || systemItemKey(a).localeCompare(systemItemKey(b)));
			groups = [];
			for (const item of items) {
				let best = null;
				for (const group of groups) {
					if (group.items.some(member => member.runKey === item.runKey)) continue;
					const scores = group.items.map(member => systemMatchScore(item, member)).filter(Number.isFinite).sort((a, b) => a - b);
					if (!scores.length) continue;
					const score = scores[Math.floor(scores.length / 2)];
					if (score <= 550 && (!best || score < best.score)) best = {group, score};
				}
				if (best) best.group.items.push(item);
				else groups.push({items: [item]});
			}
			state.systemGroupsCacheKey = cacheKey;
			state.systemGroupsCache = groups;
		}
		for (const group of groups) decorateForecastGroup(group, current);
		return groups.sort((a, b) => b.active - a.active || b.models - a.models || b.items.length - a.items.length || b.members - a.members || a.key.localeCompare(b.key));
	}

	function selectedForecastGroup(groups) {
		const values = groups || forecastSystemGroups();
		if (state.isolateSystem && state.selectedGroupKeys.size) {
			// A shared/latest URL written before a new model finished loading can
			// legitimately contain only its anchor system. Once the current
			// grouping identifies a counterpart, promote that singleton to the
			// complete physical-system group. Multi-key URLs remain exact.
			if (state.mode === 'latest' && state.selectedGroupKeys.size === 1) {
				const anchorKey = [...state.selectedGroupKeys][0];
				const currentGroup = values.find(candidate => candidate.items.some(item => systemItemKey(item) === anchorKey));
				if (currentGroup && currentGroup.items.length > 1) {
					state.selectedGroupKeys = new Set(currentGroup.items.map(systemItemKey));
				}
			}
			const items = values.flatMap(candidate => candidate.items).filter(item => state.selectedGroupKeys.has(systemItemKey(item)));
			if (items.length) {
				const exact = decorateForecastGroup({items: [...items]}, currentValidTime());
				if (!state.selectedSystem || !items.some(item => item.runKey === state.selectedSystem.runKey && item.system.id === state.selectedSystem.systemId)) {
					state.selectedSystem = {runKey: items[0].runKey, systemId: items[0].system.id};
				}
				return exact;
			}
			// Reanalysis metadata may trigger a render while the referenced
			// forecast payload is still loading. Keep the URL-owned selection
			// pending; loadSelectedModels will validate it once all runs settle.
			if (state.loading || state.requestedSystem) return null;
			clearForecastSelection();
		}
		let group = state.selectedSystem
			? values.find(candidate => candidate.items.some(item => item.runKey === state.selectedSystem.runKey && item.system.id === state.selectedSystem.systemId))
			: null;
		if (!group) {
			if (state.isolateSystem) state.isolateSystem = false;
			group = values[0] || null;
			const anchor = group && (group.items.find(item => systemTimeline(item).points.some(point => Math.abs(point.time - currentValidTime()) <= 1.1 * 3600000)) || group.items[0]);
			state.selectedSystem = anchor ? {runKey: anchor.runKey, systemId: anchor.system.id} : null;
		} else if (state.isolateSystem && !state.selectedGroupKeys.size) {
			state.selectedGroupKeys = new Set(group.items.map(systemItemKey));
		}
		return group;
	}

	function closestAnalysisTrack(items, group, markerForItem) {
		if (!group || !items.length) return [];
		const reference = groupReference(group);
		if (!Number.isFinite(reference.longitude) || !Number.isFinite(reference.latitude)) return items.slice(0, 1);
		const ranked = items.map(item => {
			const marker = markerForItem(item);
			return {
				item,
				distance: marker ? haversineKm(reference.longitude, reference.latitude, Number(marker[1]), Number(marker[2])) : Infinity
			};
		}).filter(value => Number.isFinite(value.distance)).sort((a, b) => a.distance - b.distance);
		return ranked.length && ranked[0].distance <= 900 ? [ranked[0].item] : [];
	}

	function analysisTracksForDisplay(items, group, markerForItem) {
		return state.isolateSystem && group ? closestAnalysisTrack(items, group, markerForItem) : items;
	}

	function groupReference(group) {
		const current = currentValidTime();
		const nearby = [];
		for (const item of group.items) {
			const points = systemTimeline(item).points;
			let point = points[0];
			for (const candidate of points) if (!point || Math.abs(candidate.time - current) < Math.abs(point.time - current)) point = candidate;
			if (point && (!Number.isFinite(current) || Math.abs(point.time - current) <= 12 * 3600000)) nearby.push(point);
		}
		const points = nearby.length ? nearby : group.items.map(item => systemTimeline(item).points[0]).filter(Boolean);
		return points.length ? {
			longitude: points.reduce((sum, point) => sum + point.longitude, 0) / points.length,
			latitude: points.reduce((sum, point) => sum + point.latitude, 0) / points.length,
			time: Math.min(...points.map(point => point.time))
		} : {longitude: NaN, latitude: NaN, time: NaN};
	}

	function groupLabel(group) {
		const reference = groupReference(group);
		const meaningful = group.items.map(item => String(item.system.label || '')).find(label => label && !/^Forecast system \d+$/i.test(label) && !/^Disturbance \d+$/i.test(label));
		const position = Number.isFinite(reference.longitude) && Number.isFinite(reference.latitude)
			? `${Math.abs(reference.latitude).toFixed(1)}°${reference.latitude < 0 ? 'S' : 'N'}, ${Math.abs(reference.longitude).toFixed(1)}°${reference.longitude < 0 ? 'W' : 'E'}`
			: 'Forecast system';
		return `${meaningful || position} · ${group.items.length} run${group.items.length === 1 ? '' : 's'}`;
	}

	function historyEntries(modelId, payload) {
		if (!state.manifest || !payload) return [];
		const current = new Date(payload.cycle_utc).getTime();
		const currentVersion = String(payload.model_version && payload.model_version.label || '');
		const source = state.mode !== 'latest'
			? archiveEntries().filter(entry => entry.model === modelId).map(entry => ({...entry, centres: entry.analysis_centres || []}))
			: ((state.manifest.analysis_history || {})[modelId] || []);
		return source.filter(entry => {
			const cycle = new Date(entry.cycle_utc).getTime();
			const age = (current - cycle) / 3600000;
			const entryVersion = String(entry.model_version && entry.model_version.label || '');
			return Number.isFinite(cycle) && age > 0 && age <= 14 * 24 && (!currentVersion || !entryVersion || currentVersion === entryVersion);
		}).sort((a, b) => new Date(b.cycle_utc).getTime() - new Date(a.cycle_utc).getTime());
	}

	function signaturePoint(centre, step) {
		let best = null;
		for (const point of centre.match_points || []) if (!best || Math.abs(Number(point[0]) - step) < Math.abs(Number(best[0]) - step)) best = point;
		return best && Math.abs(Number(best[0]) - step) <= 3.1 ? best : null;
	}

	function payloadAnalysisCentres(payload) {
		if (analysisCentreCaches.has(payload)) return analysisCentreCaches.get(payload);
		const output = [];
		for (const item of payload.systems || []) {
			const point = systemReferenceTrack(payload, item).find(value => Number(value[0]) === 0);
			if (point) output.push({system_id: String(item.id), longitude: Number(point[1]), latitude: Number(point[2])});
		}
		analysisCentreCaches.set(payload, output);
		return output;
	}

	function analysisHistory(payload, system, modelId) {
		let cache = analysisHistoryCaches.get(payload);
		if (!cache) { cache = new Map(); analysisHistoryCaches.set(payload, cache); }
		const cacheKey = `${state.mode}:${modelId}:${system.id}`;
		if (cache.has(cacheKey)) return cache.get(cacheKey);
		const forecast = systemReferenceTrack(payload, system);
		const initial = forecast.find(point => Number(point[0]) === 0);
		if (!initial) { cache.set(cacheKey, []); return []; }
		const currentCycle = new Date(payload.cycle_utc).getTime();
		let anchor = {time: currentCycle, longitude: Number(initial[1]), latitude: Number(initial[2]), systemId: String(system.id), cohort: payloadAnalysisCentres(payload)};
		let later = null;
		const matched = [];
		const maximumGap = state.mode !== 'latest' ? 60 : 30;
		for (const entry of historyEntries(modelId, payload)) {
			const entryTime = new Date(entry.cycle_utc).getTime();
			const gap = (anchor.time - entryTime) / 3600000;
			if (gap <= 0) continue;
			if (gap > maximumGap) break;
			const candidates = [];
			for (const centre of entry.centres || []) {
				const signature = signaturePoint(centre, gap);
				if (!signature) continue;
				const longitude = Number(centre.longitude);
				const latitude = Number(centre.latitude);
				const overlap = haversineKm(signature[1], signature[2], anchor.longitude, anchor.latitude);
				const origin = haversineKm(longitude, latitude, anchor.longitude, anchor.latitude);
				if (overlap > 500 || origin > Math.max(450, 45 * gap)) continue;
				const rival = (anchor.cohort || []).filter(item => String(item.system_id) !== anchor.systemId).some(item => haversineKm(signature[1], signature[2], item.longitude, item.latitude) <= overlap + 75);
				if (rival) continue;
				let prediction = 0;
				if (later) {
					const laterGap = (later.time - anchor.time) / 3600000;
					const ratio = laterGap > 0 ? gap / laterGap : 0;
					const predictedLongitude = anchor.longitude + (anchor.longitude - later.longitude) * ratio;
					const predictedLatitude = anchor.latitude + (anchor.latitude - later.latitude) * ratio;
					prediction = haversineKm(longitude, latitude, predictedLongitude, predictedLatitude);
					if (prediction > Math.max(500, 28 * gap)) continue;
				}
				candidates.push({centre, longitude, latitude, score: overlap + .15 * origin + .25 * prediction});
			}
			candidates.sort((a, b) => a.score - b.score);
			if (!candidates.length) continue;
			if (candidates.length > 1 && candidates[1].score - candidates[0].score < 75 && haversineKm(candidates[0].longitude, candidates[0].latitude, candidates[1].longitude, candidates[1].latitude) > 125) break;
			const best = candidates[0];
			const relativeStep = Math.round((entryTime - currentCycle) / 3600000);
			matched.push([relativeStep, best.longitude, best.latitude, Number(best.centre.member_count || 1), 'analysis']);
			later = anchor;
			anchor = {time: entryTime, longitude: best.longitude, latitude: best.latitude, systemId: String(best.centre.system_id), cohort: entry.centres || []};
		}
		const result = matched.reverse();
		cache.set(cacheKey, result);
		return result;
	}

	function stitchedTrack(payload, system, modelId) {
		const forecast = meanTrack(payload, system);
		const history = payload.model.kind !== 'ensemble' || forecast.some(point => Number(point[0]) === 0)
			? analysisHistory(payload, system, modelId) : [];
		return {history, points: [...history, ...forecast]};
	}

	function drawPath(context, map, points, colour, width, alpha) {
		if (!points || points.length < 2) return;
		context.beginPath();
		points.forEach((point, index) => {
			const xy = map.project(Number(point[2]), Number(point[1]));
			if (!index) context.moveTo(...xy); else context.lineTo(...xy);
		});
		context.globalAlpha = alpha;
		context.strokeStyle = colour; context.lineWidth = width; context.lineJoin = 'round'; context.lineCap = 'round';
		context.setLineDash([]); context.stroke();
		context.setLineDash([]); context.globalAlpha = 1;
	}

	function pointAt(points, step) {
		if (!points || !points.length) return null;
		let best = points[0];
		for (const point of points) if (Math.abs(Number(point[0]) - step) < Math.abs(Number(best[0]) - step)) best = point;
		return Math.abs(Number(best[0]) - step) <= 1 ? best : null;
	}

	function pointAtEpoch(points, timeMs) {
		if (!points || !points.length || !Number.isFinite(timeMs)) return null;
		const hour = timeMs / 3600000;
		let best = points[0];
		for (const point of points) if (Math.abs(Number(point[0]) - hour) < Math.abs(Number(best[0]) - hour)) best = point;
		return Math.abs(Number(best[0]) - hour) <= 1.01 ? best : null;
	}

	function drawAnalysisPath(target, points, colour, marker) {
		if (!points || points.length < 2) return;
		target.context.beginPath();
		points.forEach((point, index) => {
			const xy = target.projection.project(Number(point[2]), Number(point[1]));
			if (!index) target.context.moveTo(...xy); else target.context.lineTo(...xy);
		});
		target.context.setLineDash([]); target.context.strokeStyle = '#fffdf6'; target.context.lineWidth = 5; target.context.globalAlpha = .92; target.context.stroke();
		target.context.strokeStyle = colour; target.context.lineWidth = 2.5; target.context.globalAlpha = 1; target.context.stroke();
		if (marker) {
			const xy = target.projection.project(Number(marker[2]), Number(marker[1]));
			target.context.beginPath(); target.context.arc(xy[0], xy[1], 4.2, 0, Math.PI * 2); target.context.fillStyle = colour; target.context.fill(); target.context.strokeStyle = '#fffdf6'; target.context.lineWidth = 1.5; target.context.stroke();
		}
	}

	function runColour(entry) {
		if (state.mode !== 'latest') return state.archiveColourIndexes.get(entry.runKey)
			|| modelTrackColour(entry.model.id, entry.model.colour || entry.payload.model.colour);
		return modelTrackColour(entry.model.id, entry.model.colour || entry.payload.model.colour);
	}

	function era5AnalysisTracks(validTime) {
		if (state.era5Catalogue) return era5CatalogueTracksOnDay(validTime).map(track => {
			const points = era5CataloguePoints(track);
			return {id: track.id, points, marker: validTime >= track.start && validTime <= track.end ? pointAtEpoch(points, validTime) : null};
		});
		const tracks = new Map();
		for (const entry of displayEntries()) for (const track of (entry.payload.verification || {}).tracks || []) if (!tracks.has(String(track.id))) tracks.set(String(track.id), {
			id: String(track.id),
			points: track.points,
			marker: pointAt(track.points, stepForPayload(entry.payload))
		});
		if (atlasContextTrackActive(validTime) && !tracks.has(state.atlasContextTrack.id)) tracks.set(state.atlasContextTrack.id, {
			id: state.atlasContextTrack.id,
			points: state.atlasContextTrack.points,
			marker: pointAtEpoch(state.atlasContextTrack.points, validTime)
		});
		return [...tracks.values()];
	}

	function drawTracks(systemGroups) {
		const target = canvasContext('#mlaForecastTracks');
		const selectedGroup = selectedForecastGroup(systemGroups);
		const selectedKeys = new Set(selectedGroup ? selectedGroup.items.map(systemItemKey) : []);
		const visibleSystemKeys = state.isolateSystem ? selectedKeys : null;
		const analysisCounts = Object.fromEntries([...state.analysisSources].map(source => [source, 0]));
		let hoveredItem = null;
		for (const entry of displayEntries()) {
			const {model, payload, runKey} = entry;
			const current = stepForPayload(payload);
			const colour = runColour(entry);
			for (const system of payload.systems || []) {
				if (visibleSystemKeys && !visibleSystemKeys.has(`${runKey}:${system.id}`)) continue;
				const paths = forecastMapPaths(payload, system);
				const key = `${runKey}:${system.id}`;
				const selected = selectedKeys.has(key);
				if (state.mode === 'latest' && state.hoveredSystemKey === key && !selected) hoveredItem = {entry, system};
				for (const points of paths.memberPaths) drawPath(target.context, target.projection, points, colour, 1, selected ? .6 : .3);
				const mean = paths.mean;
				const stitched = stitchedTrack(payload, system, model.id);
				// Operational-style distinction: previous analyses are a thin solid
				// history, while every forecast lead retains one thicker solid path.
				// The valid-time slider moves the marker; it does not restyle a path
				// as an artificial "past" and "future" forecast segment.
				if (selected) {
					drawPath(target.context, target.projection, stitched.history, '#fffdf6', 3.6, .92);
					for (const points of paths.meanPaths) drawPath(target.context, target.projection, points, '#fffdf6', payload.model.kind === 'ensemble' ? 6.2 : 6.6, .96);
				}
				drawPath(target.context, target.projection, stitched.history, colour, selected ? 1.8 : 1.25, selected ? .9 : .62);
				for (const points of paths.meanPaths) drawPath(target.context, target.projection, points, colour, payload.model.kind === 'ensemble' ? 3.1 : 3.5, selected ? 1 : .9);
				if (selected) for (const point of stitched.history) {
					const xy = target.projection.project(point[2], point[1]);
					target.context.beginPath(); target.context.arc(xy[0], xy[1], 2.8, 0, Math.PI * 2);
					target.context.fillStyle = colour; target.context.fill(); target.context.lineWidth = 1.1; target.context.strokeStyle = '#fffdf6'; target.context.stroke();
				}
				const marker = payload.model.kind === 'ensemble' ? mean.find(point => Math.abs(Number(point[0]) - current) < .01) : pointAt(mean, current);
				if (marker) {
					const xy = target.projection.project(marker[2], marker[1]);
					target.context.beginPath(); target.context.arc(xy[0], xy[1], selected ? 7 : 5.3, 0, Math.PI * 2);
					target.context.fillStyle = colour; target.context.fill(); target.context.lineWidth = selected ? 3 : 2; target.context.strokeStyle = '#fffdf6'; target.context.stroke();
				} else if (payload.model.kind === 'ensemble') {
					target.context.fillStyle = colour;
					drawMemberMarkers(target, paths, current, selected);
				}
			}
		}
		if (hoveredItem) {
			const {entry, system} = hoveredItem;
			const colour = runColour(entry);
			const paths = forecastMapPaths(entry.payload, system);
			const mean = paths.mean;
			const stitched = stitchedTrack(entry.payload, system, entry.model.id);
			drawPath(target.context, target.projection, stitched.history, '#fffdf6', 4.4, .96);
			for (const points of paths.meanPaths) drawPath(target.context, target.projection, points, '#fffdf6', 7.2, .98);
			drawPath(target.context, target.projection, stitched.history, colour, 2.2, 1);
			for (const points of paths.meanPaths) drawPath(target.context, target.projection, points, colour, 4.2, 1);
			for (const points of paths.memberPaths) drawPath(target.context, target.projection, points, colour, 1.3, 1);
			const current = stepForPayload(entry.payload);
			const marker = entry.payload.model.kind === 'ensemble' ? mean.find(point => Math.abs(Number(point[0]) - current) < .01) : pointAt(mean, current);
			if (marker) {
				const xy = target.projection.project(marker[2], marker[1]);
				target.context.beginPath(); target.context.arc(xy[0], xy[1], 7.2, 0, Math.PI * 2);
				target.context.fillStyle = colour; target.context.fill(); target.context.lineWidth = 2.5; target.context.strokeStyle = '#fffdf6'; target.context.stroke();
			} else if (entry.payload.model.kind === 'ensemble') {
				target.context.fillStyle = colour;
				drawMemberMarkers(target, paths, current, true);
			}
		}
		if (state.mode !== 'latest' && state.analysisSources.size) {
			const validTime = currentValidTime() == null ? archiveTargetTime() : currentValidTime();
			for (const source of ALTERNATIVE_ANALYSIS_KEYS) {
				if (!state.analysisSources.has(source)) continue;
				const sourceTracks = analysisTracksForDisplay(
					nativeReanalysisTracksOnDay(source, validTime),
					selectedGroup,
					track => pointAtEpoch(track.points, validTime)
				);
				for (const track of sourceTracks) {
					drawAnalysisPath(target, track.points, ANALYSIS_TRACKS[source].colour, pointAtEpoch(track.points, validTime));
					analysisCounts[source]++;
				}
			}
			const era5Tracks = era5AnalysisTracks(validTime);
			if (state.analysisSources.has('era5')) for (const item of analysisTracksForDisplay(era5Tracks, selectedGroup, value => value.marker)) {
				drawAnalysisPath(target, item.points, ANALYSIS_TRACKS.era5.colour, item.marker);
				analysisCounts.era5++;
			}
		}
		drawAnnotations(target);
		return analysisCounts;
	}

	function evolutionCanvasContext() {
		const canvas = $('#mlaForecastEvolution');
		const rectangle = canvas.getBoundingClientRect();
		const width = Math.max(1, rectangle.width), height = Math.max(1, rectangle.height);
		const ratio = Math.min(2, window.devicePixelRatio || 1);
		if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
			canvas.width = Math.round(width * ratio); canvas.height = Math.round(height * ratio);
		}
		const context = canvas.getContext('2d');
		context.setTransform(ratio, 0, 0, ratio, 0, 0);
		context.clearRect(0, 0, width, height);
		return {canvas, context, width, height};
	}

	function sampledWeatherValue(record, payload, frame, longitude, latitude) {
		if (!record || !payload || !payload.grid) return null;
		const shape = record.field.shape || [];
		if (shape.length !== 3 || frame < 0 || frame >= shape[0]) return null;
		const ny = Number(shape[1]), nx = Number(shape[2]), grid = payload.grid;
		const x = clamp(Math.round((Number(longitude) - Number(grid.west)) / (Number(grid.east) - Number(grid.west)) * (nx - 1)), 0, nx - 1);
		const y = clamp(Math.round((Number(latitude) - Number(grid.south)) / (Number(grid.north) - Number(grid.south)) * (ny - 1)), 0, ny - 1);
		const encoded = record.decoded[frame * ny * nx + y * nx + x];
		return Number(encoded) * Number(record.field.scale) + Number(record.field.offset || 0);
	}

	async function buildForecastEvolutionSeries(item) {
		const cycle = new Date(item.payload.cycle_utc).getTime();
		const tracks = tracksForSystem(item.payload, item.system);
		const byStep = new Map();
		const byMember = new Map();
		const precipitationByStep = new Map();
		const precipitationByMember = new Map();
		for (const track of tracks) {
			const member = String(track.member || track.id || 'member');
			if (!byMember.has(member)) byMember.set(member, new Map());
			if (!precipitationByMember.has(member)) precipitationByMember.set(member, new Map());
			for (const point of track.points || []) {
				if (point[7] === 'i' || !Number.isFinite(Number(point[3]))) continue;
				const step = Number(point[0]);
				if (!byStep.has(step)) byStep.set(step, []);
				byStep.get(step).push(Number(point[3]));
				const memberSteps = byMember.get(member);
				if (!memberSteps.has(step)) memberSteps.set(step, []);
				memberSteps.get(step).push(Number(point[3]));
			}
			for (const point of track.centre_precipitation_24h || []) {
				const step = Number(point[0]), value = Number(point[1]);
				if (!Number.isFinite(step) || !Number.isFinite(value)) continue;
				if (!precipitationByStep.has(step)) precipitationByStep.set(step, []);
				precipitationByStep.get(step).push(value);
				const memberSteps = precipitationByMember.get(member);
				if (!memberSteps.has(step)) memberSteps.set(step, []);
				memberSteps.get(step).push(value);
			}
		}
		const stepSeries = values => [...values.entries()].sort((a, b) => a[0] - b[0]).map(([step, samples]) => ({
			step,
			time: cycle + step * 3600000,
			value: samples.reduce((sum, value) => sum + value, 0) / samples.length
		}));
		const vorticity = stepSeries(byStep);
		const members = [...byMember.entries()].map(([member, values]) => ({
			member,
			vorticity: stepSeries(values),
			precipitation: stepSeries(precipitationByMember.get(member) || new Map())
		})).filter(record => record.vorticity.length || record.precipitation.length);
		let precipitation = stepSeries(precipitationByStep);
		const precipitationRecord = item.payload.weather && item.payload.weather.precipitation
			? await decodeWeather(item.payload, 'precipitation')
			: null;
		if (!precipitation.length && precipitationRecord) {
			const mean = new Map(systemReferenceTrack(item.payload, item.system).map(point => [Number(point[0]), point]));
			const native = (item.payload.steps || []).map((step, frame) => {
				const point = mean.get(Number(step));
				if (!point) return null;
				return {step: Number(step), frame, longitude: point[1], latitude: point[2]};
			}).filter(Boolean);
			precipitation = native.map(point => ({
				step: point.step,
				time: cycle + point.step * 3600000,
				value: sampledWeatherValue(precipitationRecord, item.payload, point.frame, point.longitude, point.latitude)
			})).filter(point => Number.isFinite(point.value));
		}
		return {vorticity, precipitation, members};
	}

	async function forecastEvolutionSeries(item) {
		let cache = evolutionSeriesCaches.get(item.payload);
		if (!cache) { cache = new Map(); evolutionSeriesCaches.set(item.payload, cache); }
		if (!cache.has(item.system.id)) cache.set(item.system.id, buildForecastEvolutionSeries(item));
		try { return await cache.get(item.system.id); }
		catch (error) { cache.delete(item.system.id); throw error; }
	}

	function nativeAnalysisEvolutionSeries(track) {
		return {
			vorticity: (track.points || []).map(point => ({time: Number(point[0]) * HOUR_MS, value: point[4] == null ? NaN : Number(point[4])})).filter(point => Number.isFinite(point.time) && Number.isFinite(point.value)),
			precipitation: (track.points || []).map(point => ({time: Number(point[0]) * HOUR_MS, value: point[5] == null ? NaN : Number(point[5])})).filter(point => Number.isFinite(point.time) && Number.isFinite(point.value)),
			members: []
		};
	}

	async function era5AnalysisEvolutionSeries(trackId) {
		const asset = await ensureEra5AnalysisSeries();
		const points = asset && asset.tracks[String(trackId)];
		if (!points) return {vorticity: [], precipitation: [], members: []};
		return {
			vorticity: points.map(point => ({time: Number(point[0]) * HOUR_MS, value: point[1] == null ? NaN : Number(point[1]) / 10})).filter(point => Number.isFinite(point.time) && Number.isFinite(point.value)),
			precipitation: points.map(point => ({time: Number(point[0]) * HOUR_MS, value: point[2] == null ? NaN : Number(point[2]) / 10})).filter(point => Number.isFinite(point.time) && Number.isFinite(point.value)),
			members: []
		};
	}

	async function selectedAnalysisEvolutionSeries(group) {
		if (state.mode === 'latest' || !group) return [];
		const target = currentValidTime() == null ? archiveTargetTime() : currentValidTime();
		const output = [];
		for (const source of state.analysisSources) {
			let selected = [];
			if (source === 'era5') selected = closestAnalysisTrack(era5AnalysisTracks(target), group, track => track.marker);
			else selected = closestAnalysisTrack(nativeReanalysisTracksOnDay(source, target), group, track => pointAtEpoch(track.points, target));
			if (!selected.length) continue;
			try {
				const values = source === 'era5'
					? await era5AnalysisEvolutionSeries(selected[0].id)
					: nativeAnalysisEvolutionSeries(selected[0]);
				output.push({source, values, colour: ANALYSIS_TRACKS[source].colour, label: `${ANALYSIS_TRACKS[source].label} analysis`});
			} catch (error) {
				console.warn(`${ANALYSIS_TRACKS[source].label} timeline diagnostics unavailable`, error);
			}
		}
		return output;
	}

	function chartNumber(value, digits) {
		return Number(value).toLocaleString('en-GB', {maximumFractionDigits: digits, minimumFractionDigits: digits});
	}

	function compactCycleLabel(value) {
		const date = new Date(value);
		if (!Number.isFinite(date.getTime())) return '';
		const day = new Intl.DateTimeFormat('en-GB', {timeZone: 'UTC', day: '2-digit', month: 'short'}).format(date);
		return `${day} ${String(date.getUTCHours()).padStart(2, '0')}Z`;
	}

	function evolutionRunLabel(item) {
		return `${item.model.label} · ${compactCycleLabel(item.payload.cycle_utc)}`;
	}

	function chartRunLabel(item, group) {
		return group.items.filter(member => member.model.id === item.model.id).length > 1
			? evolutionRunLabel(item)
			: item.model.label;
	}

	function updateEvolutionControls(groups, group, analysisSeries) {
		const select = $('#mlaForecastEvolutionSystem');
		let choices = groups;
		if (!groups.some(candidate => candidate.key === group.key)) {
			const exactKeys = new Set(group.items.map(systemItemKey));
			choices = [group, ...groups.filter(candidate => !candidate.items.some(item => exactKeys.has(systemItemKey(item))))];
		}
		select.innerHTML = choices.map(candidate => `<option value="${esc(candidate.key)}">${esc(groupLabel(candidate))}</option>`).join('');
		select.value = group.key;
		select.disabled = choices.length < 2;
		$('#mlaForecastEvolutionLegend').innerHTML = [
			...group.items.map(item => `<span><i style="--run-colour:${esc(runColour(item))}" aria-hidden="true"></i>${esc(chartRunLabel(item, group))}</span>`),
			...(analysisSeries || []).map(item => `<span><i style="--run-colour:${esc(item.colour)}" aria-hidden="true"></i>${esc(item.label)}</span>`)
		].join('');
	}

	function drawEvolutionLine(context, points, x, y, colour, dash, markers, width, alpha) {
		if (!points.length) return;
		context.save();
		context.globalAlpha = alpha == null ? 1 : alpha;
		context.beginPath();
		points.forEach((point, index) => { if (!index) context.moveTo(x(point.time), y(point.value)); else context.lineTo(x(point.time), y(point.value)); });
		context.strokeStyle = colour; context.lineWidth = width == null ? 2 : width; context.lineJoin = 'round'; context.lineCap = 'round'; context.setLineDash(dash); context.stroke();
		if (markers && points.length > 1) {
			const stride = Math.max(1, Math.ceil(points.length / 14));
			context.setLineDash([]); context.fillStyle = '#fffdf6'; context.strokeStyle = colour; context.lineWidth = 1.3;
			for (let index = 0; index < points.length; index += stride) {
				context.beginPath(); context.arc(x(points[index].time), y(points[index].value), 2.2, 0, Math.PI * 2); context.fill(); context.stroke();
			}
		}
		context.restore();
	}

	function requestEvolutionWeather(group) {
		for (const item of group.items) {
			if (!weatherFields(item).has('precipitation') || item.payload.weather || state.fullLoads.has(item.runKey) || state.fullFailures.has(item.runKey)) continue;
			ensureFullPayload(item.runKey).then(() => scheduleRender()).catch(error => {
				state.fullFailures.add(item.runKey);
				console.warn(`Forecast evolution weather unavailable for ${item.runKey}`, error);
				scheduleRender();
			});
		}
	}

	async function drawForecastEvolution(systemGroups, renderSerial) {
		const section = $('#mlaForecastEvolutionPanel');
		const group = selectedForecastGroup(systemGroups);
		section.hidden = !group;
		if (!group) return;
		const {canvas, context, width, height} = evolutionCanvasContext();
		const forecastSeries = (await Promise.all(group.items.map(async item => ({item, values: await forecastEvolutionSeries(item)}))))
			.filter(item => item.values.vorticity.length || item.values.precipitation.length);
		const analysisSeries = await selectedAnalysisEvolutionSeries(group);
		if (renderSerial !== state.renderSerial) return;
		updateEvolutionControls(systemGroups, group, analysisSeries);
		const series = [...forecastSeries, ...analysisSeries];
		if (!series.length) return;
		const dark = getComputedStyle(root).getPropertyValue('--mla-ink').trim() || '#28211a';
		const muted = getComputedStyle(root).getPropertyValue('--mla-muted').trim() || '#716b63';
		const line = getComputedStyle(root).getPropertyValue('--mla-line').trim() || '#d8d0c4';
		const compact = width < 560;
		const left = compact ? 57 : 64, right = 18, top = 13, bottom = 44, gap = 45;
		const plotWidth = Math.max(1, width - left - right);
		const panelHeight = Math.max(58, (height - top - bottom - gap) / 2);
		const vortTop = top, rainTop = top + panelHeight + gap;
		const memberVorticity = state.showMembers
			? forecastSeries.flatMap(item => item.item.payload.model.kind === 'ensemble' ? item.values.members.flatMap(member => member.vorticity) : [])
			: [];
		const memberPrecipitation = state.showMembers
			? forecastSeries.flatMap(item => item.item.payload.model.kind === 'ensemble' ? item.values.members.flatMap(member => member.precipitation || []) : [])
			: [];
		const times = [...series.flatMap(item => [...item.values.vorticity, ...item.values.precipitation]), ...memberVorticity, ...memberPrecipitation].map(point => point.time).filter(Number.isFinite);
		const first = Math.min(...times), last = Math.max(...times), span = Math.max(3600000, last - first);
		const x = time => left + (Number(time) - first) / span * plotWidth;
		const vortMaximum = Math.max(1, ...series.flatMap(item => item.values.vorticity.map(point => point.value)), ...memberVorticity.map(point => point.value)) * 1.08;
		const rainMaximum = Math.max(1, ...series.flatMap(item => item.values.precipitation.map(point => point.value)), ...memberPrecipitation.map(point => point.value)) * 1.08;
		const yVort = value => vortTop + panelHeight * (1 - Number(value) / vortMaximum);
		const yRain = value => rainTop + panelHeight * (1 - Number(value) / rainMaximum);
		context.font = '12px "effra", Effra, Arial, sans-serif';
		context.strokeStyle = line; context.fillStyle = muted; context.lineWidth = 1;
		context.textBaseline = 'middle';
		for (const [panelTop, maximum, digits] of [[vortTop, vortMaximum, 1], [rainTop, rainMaximum, 0]]) {
			for (let index = 0; index <= 3; index++) {
				const fraction = index / 3, yy = panelTop + panelHeight * (1 - fraction);
				context.beginPath(); context.moveTo(left, yy); context.lineTo(width - right, yy); context.stroke();
				context.textAlign = 'right'; context.fillText(chartNumber(maximum * fraction, digits), left - 8, yy);
			}
		}
		const ticks = compact ? 3 : 5;
		context.textAlign = 'center';
		for (let index = 0; index <= ticks; index++) {
			const time = first + span * index / ticks, xx = x(time), date = new Date(time);
			context.strokeStyle = line; context.beginPath();
			context.moveTo(xx, vortTop); context.lineTo(xx, vortTop + panelHeight);
			context.moveTo(xx, rainTop); context.lineTo(xx, rainTop + panelHeight); context.stroke();
			context.fillStyle = muted; context.textBaseline = 'top';
			context.fillText(new Intl.DateTimeFormat('en-GB', {timeZone: 'UTC', day: '2-digit', month: 'short'}).format(date), xx, rainTop + panelHeight + 8);
			context.fillText(`${String(date.getUTCHours()).padStart(2, '0')}Z`, xx, rainTop + panelHeight + 23);
		}
		context.save();
		context.strokeStyle = dark; context.globalAlpha = .28; context.lineWidth = 1.15;
		context.beginPath(); context.moveTo(left, vortTop + panelHeight + gap / 2); context.lineTo(width - right, vortTop + panelHeight + gap / 2); context.stroke();
		context.restore();
		const dashPatterns = [[], [8, 3], [2, 3], [11, 3, 2, 3], [5, 3]];
		if (state.showMembers) forecastSeries.forEach(record => {
			if (record.item.payload.model.kind !== 'ensemble') return;
			const colour = runColour(record.item);
			const alpha = clamp(.62 / Math.sqrt(Math.max(1, record.values.members.length)), .075, .22);
			for (const member of record.values.members) {
				drawEvolutionLine(context, member.vorticity, x, yVort, colour, [], false, .85, alpha);
				drawEvolutionLine(context, member.precipitation || [], x, yRain, colour, [], false, .75, alpha);
			}
		});
		series.forEach((record, index) => {
			const colour = record.item ? runColour(record.item) : record.colour;
			const dash = record.item ? dashPatterns[index % dashPatterns.length] : [];
			drawEvolutionLine(context, record.values.vorticity, x, yVort, colour, dash, false, 2.7, 1);
			drawEvolutionLine(context, record.values.precipitation, x, yRain, colour, dash, true, 2.2, .96);
		});
		if (!series.some(record => record.values.precipitation.length)) {
			context.fillStyle = muted; context.textAlign = 'center'; context.textBaseline = 'middle';
			context.fillText('Precipitation unavailable for these track-only runs', left + plotWidth / 2, rainTop + panelHeight / 2);
		}
		const current = currentValidTime();
		if (current >= first && current <= last) {
			context.save(); context.setLineDash([5, 4]); context.strokeStyle = dark; context.lineWidth = 1.25;
			context.beginPath(); context.moveTo(x(current), vortTop); context.lineTo(x(current), rainTop + panelHeight); context.stroke(); context.restore();
		}
		context.save(); context.translate(15, vortTop + panelHeight / 2); context.rotate(-Math.PI / 2); context.textAlign = 'center'; context.textBaseline = 'middle'; context.fillStyle = dark; context.fillText('Tracked 850-hPa vorticity (10⁻⁵ s⁻¹)', 0, 0); context.restore();
		context.save(); context.translate(15, rainTop + panelHeight / 2); context.rotate(-Math.PI / 2); context.textAlign = 'center'; context.textBaseline = 'middle'; context.fillStyle = dark; context.fillText('Trailing 24 h rain (mm)', 0, 0); context.restore();
		canvas._forecastTimeline = {left, right: width - right, first, last};
		const status = $('#mlaForecastEvolutionStatus');
		const rainAvailable = group.items.filter(item => weatherFields(item).has('precipitation') || tracksForSystem(item.payload, item.system).some(track => (track.centre_precipitation_24h || []).length)).length;
		const rainLoaded = forecastSeries.filter(record => record.values.precipitation.length).length;
		const rainLoading = group.items.filter(item => state.fullLoads.has(item.runKey)).length;
		const ensembleMembers = state.showMembers ? forecastSeries.reduce((sum, record) => sum + (record.item.payload.model.kind === 'ensemble' ? record.values.members.length : 0), 0) : 0;
		status.textContent = `${group.items.length} model/run mean${group.items.length === 1 ? '' : 's'}`
			+ (ensembleMembers ? ` · thin: ${ensembleMembers} ensemble members` : '')
			+ (analysisSeries.length ? ` · ${analysisSeries.map(item => item.label).join(', ')}` : '')
			+ (rainLoading ? ` · loading mean precipitation for ${rainLoading}` : rainAvailable ? ` · mean precipitation ${rainLoaded}/${rainAvailable}` : ' · precipitation unavailable');
		requestEvolutionWeather(group);
	}

	const VERIFICATION_METRICS = Object.freeze({
		position: {label: 'Median position error', unit: 'km', decimals: 0, lead: true, lower: true},
		track: {label: 'Lifecycle median position error', unit: 'km', decimals: 0, lower: true},
		genesis: {label: 'Median absolute genesis-time error', unit: 'h', decimals: 0, lower: true},
		lysis: {label: 'Median absolute lysis-time error', unit: 'h', decimals: 0, lower: true},
		category: {label: 'Mean peak-category bias', unit: 'classes', decimals: 2, signed: true},
		pod: {label: 'Probability of detection', unit: '%', decimals: 0, lead: true},
		far: {label: 'False-alarm ratio', unit: '%', decimals: 0, lead: true, lower: true},
		csi: {label: 'Critical-success index', unit: '%', decimals: 0, lead: true}
	});

	function verificationCanvasContext() {
		const canvas = $('#mlaForecastVerificationChart');
		const rectangle = canvas.getBoundingClientRect();
		const width = Math.max(1, rectangle.width), height = Math.max(1, rectangle.height);
		const ratio = Math.min(2, window.devicePixelRatio || 1);
		if (canvas.width !== Math.round(width * ratio) || canvas.height !== Math.round(height * ratio)) {
			canvas.width = Math.round(width * ratio); canvas.height = Math.round(height * ratio);
		}
		const context = canvas.getContext('2d');
		context.setTransform(ratio, 0, 0, ratio, 0, 0);
		context.clearRect(0, 0, width, height);
		return {canvas, context, width, height};
	}

	function finiteMedian(values) {
		const finite = values.map(Number).filter(Number.isFinite).sort((a, b) => a - b);
		if (!finite.length) return null;
		const middle = Math.floor(finite.length / 2);
		return finite.length % 2 ? finite[middle] : (finite[middle - 1] + finite[middle]) / 2;
	}

	function finiteQuantile(values, probability) {
		const finite = values.map(Number).filter(Number.isFinite).sort((a, b) => a - b);
		if (!finite.length) return null;
		const index = (finite.length - 1) * probability, lower = Math.floor(index), upper = Math.ceil(index);
		return finite[lower] + (finite[upper] - finite[lower]) * (index - lower);
	}

	function payloadVerificationMatches(payload) {
		const tracks = new Map((payload.tracks || []).map(track => [String(track.id), track]));
		const ranked = [...((payload.verification || {}).matches || [])].sort((a, b) => {
			const score = item => Number(item.median_distance_km || Infinity) + .2 * Number(item.p90_distance_km || Infinity) - Math.min(Number(item.overlap_hours || 0), 72) * 2;
			return score(a) - score(b) || String(a.forecast_track_id).localeCompare(String(b.forecast_track_id));
		});
		const forecastUsed = new Set(), eraUsed = new Set(), output = [];
		for (const match of ranked) {
			const track = tracks.get(String(match.forecast_track_id));
			if (!track) continue;
			const member = String(match.member || track.member || 'det');
			const forecastKey = `${member}:${match.forecast_track_id}`, eraKey = `${member}:${match.era5_track_id}`;
			if (forecastUsed.has(forecastKey) || eraUsed.has(eraKey)) continue;
			forecastUsed.add(forecastKey); eraUsed.add(eraKey); output.push({...match, member});
		}
		return output;
	}

	function selectedVerificationSeries(group) {
		if (!group) return [];
		const output = [];
		for (const item of group.items) {
			const ids = new Set(item.system.track_ids || []);
			const tracks = new Map((item.payload.tracks || []).filter(track => ids.has(track.id)).map(track => [String(track.id), track]));
			const eraTracks = new Map((((item.payload.verification || {}).tracks) || []).map(track => [String(track.id), track]));
			const matches = payloadVerificationMatches(item.payload).filter(match => tracks.has(String(match.forecast_track_id)) && eraTracks.has(String(match.era5_track_id)));
			const support = new Map();
			for (const match of matches) {
				if (!support.has(String(match.era5_track_id))) support.set(String(match.era5_track_id), new Set());
				support.get(String(match.era5_track_id)).add(match.member);
			}
			const dominant = [...support.entries()].sort((a, b) => b[1].size - a[1].size || a[0].localeCompare(b[0]))[0];
			if (!dominant) continue;
			const selected = matches.filter(match => String(match.era5_track_id) === dominant[0]);
			const byStep = new Map(), lifecycle = [], categories = [];
			for (const match of selected) {
				const track = tracks.get(String(match.forecast_track_id)), era = eraTracks.get(String(match.era5_track_id));
				const forecastClock = new Map((track.points || []).filter(point => point.length < 8 || String(point[7]).toLowerCase() === 'o').map(point => [Number(point[0]), point]));
				const eraClock = new Map((era.points || []).map(point => [Number(point[0]), point]));
				const errors = [];
				for (const [step, point] of forecastClock) {
					const reference = eraClock.get(step);
					if (!reference) continue;
					const error = haversineKm(point[1], point[2], reference[1], reference[2]);
					errors.push(error);
					if (!byStep.has(step)) byStep.set(step, []);
					byStep.get(step).push(error);
				}
				if (errors.length) lifecycle.push(finiteMedian(errors));
				if (track.maximum_provisional_category != null && era.category != null) categories.push(Number(track.maximum_provisional_category) - Number(era.category));
			}
			const cycle = new Date(item.payload.cycle_utc).getTime();
			const points = [...byStep.entries()].sort((a, b) => a[0] - b[0]).map(([step, values]) => ({
				step, time: cycle + step * HOUR_MS, value: finiteMedian(values), low: finiteQuantile(values, .25), high: finiteQuantile(values, .75), members: values.length
			}));
			const expected = Math.max(Number((item.payload.members || {}).expected || 0), Number((item.payload.members || {}).available || 0), Number(item.system.member_count || 0), 1);
			output.push({
				item, eraId: Number(dominant[0]), points, matchedMembers: dominant[1].size, expectedMembers: expected,
				lifecycle: finiteMedian(lifecycle), categoryBias: finiteMedian(categories)
			});
		}
		return output;
	}

	function setVerificationKpis(values) {
		$('#mlaForecastVerificationKpis').innerHTML = values.map(item => `<div class="mla-forecast-verification-kpi"><span>${esc(item.label)}</span><strong>${esc(item.value)}</strong></div>`).join('');
	}

	function setVerificationStatus(value) {
		const node = $('#mlaForecastVerificationStatus');
		node.textContent = value;
		node.dataset.baseStatus = value;
	}

	function drawVerificationMessage(message) {
		const {canvas, context, width, height} = verificationCanvasContext();
		context.font = '13px "effra", Effra, Arial, sans-serif'; context.fillStyle = getComputedStyle(root).getPropertyValue('--mla-muted').trim() || '#716b63';
		context.textAlign = 'center'; context.textBaseline = 'middle'; context.fillText(message, width / 2, height / 2);
		canvas._verificationPoints = [];
	}

	function drawSelectedVerification(group) {
		const records = selectedVerificationSeries(group);
		if (!records.length) {
			setVerificationKpis([{label: 'ERA5 matches', value: '0'}, {label: 'Matched members', value: '0'}, {label: 'Current error', value: '—'}, {label: 'Lifecycle median', value: '—'}]);
			drawVerificationMessage('No one-to-one ERA5 match is available for this selected storm.');
			setVerificationStatus('Verification is unavailable when the forecast lies outside the ERA5 v5.6 period or does not pass the spatial-overlap gate.');
			return;
		}
		const current = currentValidTime();
		const currentErrors = records.flatMap(record => record.points.filter(point => Math.abs(point.time - current) <= .6 * HOUR_MS).map(point => point.value));
		const matched = records.reduce((sum, record) => sum + record.matchedMembers, 0), expected = records.reduce((sum, record) => sum + record.expectedMembers, 0);
		const lifecycleMedian = finiteMedian(records.map(record => record.lifecycle));
		setVerificationKpis([
			{label: 'ERA5 systems', value: String(new Set(records.map(record => record.eraId)).size)},
			{label: 'Matched members', value: `${matched}/${expected}`},
			{label: 'Current error', value: currentErrors.length ? `${chartNumber(finiteMedian(currentErrors), 0)} km` : '—'},
			{label: 'Lifecycle median', value: Number.isFinite(lifecycleMedian) ? `${chartNumber(lifecycleMedian, 0)} km` : '—'}
		]);
		const {canvas, context, width, height} = verificationCanvasContext();
		const left = width < 560 ? 54 : 62, right = 18, top = 42, bottom = 43, plotWidth = Math.max(1, width - left - right), plotHeight = Math.max(1, height - top - bottom);
		const times = records.flatMap(record => record.points.map(point => point.time));
		const first = Math.min(...times), last = Math.max(...times), span = Math.max(HOUR_MS, last - first);
		const values = records.flatMap(record => record.points.map(point => point.high));
		const maximum = Math.max(50, finiteQuantile(values, .98) || 50) * 1.08;
		const x = value => left + (value - first) / span * plotWidth, y = value => top + plotHeight * (1 - clamp(value / maximum, 0, 1));
		const ink = getComputedStyle(root).getPropertyValue('--mla-ink').trim() || '#28211a', muted = getComputedStyle(root).getPropertyValue('--mla-muted').trim() || '#716b63', line = getComputedStyle(root).getPropertyValue('--mla-line').trim() || '#d8d0c4';
		context.font = '12px "effra", Effra, Arial, sans-serif'; context.lineWidth = 1; context.strokeStyle = line; context.fillStyle = muted;
		for (let index = 0; index <= 4; index++) {
			const value = maximum * index / 4, yy = y(value); context.beginPath(); context.moveTo(left, yy); context.lineTo(width - right, yy); context.stroke();
			context.textAlign = 'right'; context.textBaseline = 'middle'; context.fillText(chartNumber(value, 0), left - 7, yy);
		}
		const ticks = width < 560 ? 3 : 5;
		for (let index = 0; index <= ticks; index++) {
			const time = first + span * index / ticks, xx = x(time), date = new Date(time); context.beginPath(); context.moveTo(xx, top); context.lineTo(xx, top + plotHeight); context.stroke();
			context.textAlign = 'center'; context.textBaseline = 'top'; context.fillText(new Intl.DateTimeFormat('en-GB', {timeZone: 'UTC', day: '2-digit', month: 'short'}).format(date), xx, top + plotHeight + 7);
			context.fillText(`${String(date.getUTCHours()).padStart(2, '0')}Z`, xx, top + plotHeight + 21);
		}
		const hover = [];
		records.forEach((record, index) => {
			const colour = runColour(record.item), points = record.points.filter(point => point.value <= maximum);
			if (points.length > 1 && points.some(point => point.high > point.low)) {
				context.beginPath(); points.forEach((point, pointIndex) => pointIndex ? context.lineTo(x(point.time), y(point.high)) : context.moveTo(x(point.time), y(point.high)));
				for (let pointIndex = points.length - 1; pointIndex >= 0; pointIndex--) context.lineTo(x(points[pointIndex].time), y(points[pointIndex].low));
				context.closePath(); context.fillStyle = colourWithAlpha(colour, .12); context.fill();
			}
			drawEvolutionLine(context, points, point => x(point), point => y(point), colour, [], true, 2.5, 1);
			for (const point of points) hover.push({x: x(point.time), y: y(point.value), text: `${chartRunLabel(record.item, group)} · ${formatUtc(point.time)} · ${chartNumber(point.value, 0)} km · ${point.members} member${point.members === 1 ? '' : 's'}`});
			context.fillStyle = colour; context.fillRect(left + index * Math.min(150, plotWidth / records.length), 12, 18, 3);
			context.fillStyle = ink; context.textAlign = 'left'; context.textBaseline = 'middle'; context.fillText(record.item.model.label, left + 23 + index * Math.min(150, plotWidth / records.length), 14);
		});
		if (current >= first && current <= last) { context.save(); context.setLineDash([5, 4]); context.strokeStyle = ink; context.beginPath(); context.moveTo(x(current), top); context.lineTo(x(current), top + plotHeight); context.stroke(); context.restore(); }
		context.save(); context.translate(15, top + plotHeight / 2); context.rotate(-Math.PI / 2); context.textAlign = 'center'; context.fillStyle = ink; context.fillText('Position error (km)', 0, 0); context.restore();
		canvas._verificationPoints = hover;
		canvas.setAttribute('aria-label', `Selected-storm ERA5 position error for ${records.length} forecast runs`);
		const categories = records.map(record => record.categoryBias).filter(Number.isFinite);
		setVerificationStatus(`One-to-one within each member · ${records.length} run${records.length === 1 ? '' : 's'} · peak-category bias ${categories.length ? (finiteMedian(categories) > 0 ? '+' : '') + chartNumber(finiteMedian(categories), 1) : 'unavailable'}`);
	}

	function latestVerificationVersions(summary) {
		const output = new Map();
		for (const row of [...(summary.position_cases || []), ...(summary.lifecycle_cases || [])]) {
			const existing = output.get(row.model);
			if (!existing || String(row.cycle) > existing.cycle) output.set(row.model, {version: row.version, cycle: String(row.cycle)});
		}
		return new Map([...output].map(([model, value]) => [model, value.version]));
	}

	function renderVerificationModels(summary) {
		const latest = latestVerificationVersions(summary);
		const available = Object.keys(summary.models || {});
		for (const model of [...state.verificationModels]) if (!available.includes(model)) state.verificationModels.delete(model);
		$('#mlaForecastVerificationModels').innerHTML = available.map(model => {
			const definition = summary.models[model] || {}, colour = modelTrackColour(model, definition.colour), checked = state.verificationModels.has(model);
			return `<label class="mla-forecast-verification-model" style="--model-colour:${esc(colour)}" title="${esc(latest.get(model) || '')}"><input type="checkbox" value="${esc(model)}" ${checked ? 'checked' : ''}><i aria-hidden="true"></i><span>${esc(definition.label || model)}</span></label>`;
		}).join('');
	}

	function verificationRows(summary, metric) {
		const selected = state.verificationModels;
		const latest = latestVerificationVersions(summary);
		const generationFilter = row => selected.has(row.model) && (state.verificationGeneration === 'all' || row.version === latest.get(row.model));
		if (metric === 'position') {
			let rows = (summary.position_cases || []).filter(generationFilter);
			if (state.verificationCommon && selected.size > 1) {
				const support = new Map();
				for (const row of rows) {
					const key = `${row.cycle}:${row.era5_track_id}:${row.lead}`;
					if (!support.has(key)) support.set(key, new Set());
					support.get(key).add(row.model);
				}
				rows = rows.filter(row => support.get(`${row.cycle}:${row.era5_track_id}:${row.lead}`).size === selected.size);
			}
			const grouped = new Map();
			for (const row of rows) {
				const key = `${row.model}:${row.lead}`;
				if (!grouped.has(key)) grouped.set(key, {model: row.model, lead: Number(row.lead), values: [], events: new Set()});
				grouped.get(key).values.push(Number(row.median_error_km)); grouped.get(key).events.add(Number(row.era5_track_id));
			}
			return [...grouped.values()].map(row => ({...row, value: finiteMedian(row.values), low: finiteQuantile(row.values, .25), high: finiteQuantile(row.values, .75), samples: row.values.length, eventCount: row.events.size}));
		}
		if (['track', 'genesis', 'lysis', 'category'].includes(metric)) {
			const field = {track: 'median_position_error_km', genesis: 'genesis_error_hours', lysis: 'lysis_error_hours', category: 'peak_category_error'}[metric];
			const grouped = new Map();
			for (const row of (summary.lifecycle_cases || []).filter(generationFilter)) {
				const raw = Number(row[field]); if (!Number.isFinite(raw)) continue;
				if (!grouped.has(row.model)) grouped.set(row.model, {model: row.model, values: [], events: new Set()});
				grouped.get(row.model).values.push(metric === 'genesis' || metric === 'lysis' ? Math.abs(raw) : raw); grouped.get(row.model).events.add(Number(row.era5_track_id));
			}
			return [...grouped.values()].map(row => ({...row, value: metric === 'category' ? row.values.reduce((sum, value) => sum + value, 0) / row.values.length : finiteMedian(row.values), low: finiteQuantile(row.values, .25), high: finiteQuantile(row.values, .75), samples: row.values.length, eventCount: row.events.size}));
		}
		const field = {pod: 'probability_of_detection', far: 'false_alarm_ratio', csi: 'critical_success_index'}[metric];
		const grouped = new Map();
		for (const row of (summary.occurrence_summary || []).filter(generationFilter)) {
			const key = `${row.model}:${row.lead}`;
			if (!grouped.has(key)) grouped.set(key, {model: row.model, lead: Number(row.lead), hits: 0, misses: 0, falseAlarms: 0, cycles: 0});
			const value = grouped.get(key); value.hits += Number(row.hits || 0); value.misses += Number(row.misses || 0); value.falseAlarms += Number(row.false_alarms || 0); value.cycles += Number(row.cycles || 0);
		}
		return [...grouped.values()].map(row => {
			const denominator = metric === 'pod' ? row.hits + row.misses : metric === 'far' ? row.hits + row.falseAlarms : row.hits + row.misses + row.falseAlarms;
			const numerator = metric === 'far' ? row.falseAlarms : row.hits;
			return {...row, value: denominator ? 100 * numerator / denominator : null, samples: row.cycles, eventCount: row.hits + row.misses};
		}).filter(row => Number.isFinite(row.value));
	}

	function drawAggregateVerification(summary) {
		renderVerificationModels(summary);
		const metricKey = state.verificationMetric, metric = VERIFICATION_METRICS[metricKey], rows = verificationRows(summary, metricKey);
		const common = $('#mlaForecastVerificationCommon'); common.checked = state.verificationCommon; common.disabled = metricKey !== 'position';
		$('#mlaForecastVerificationCommonLabel').title = metricKey === 'position' ? 'Restrict every selected model to the same initialization, ERA5 event and lead' : 'Common-case filtering applies to lead-specific position errors';
		if (!rows.length) {
			setVerificationKpis([{label: 'Models', value: String(state.verificationModels.size)}, {label: 'Cases', value: '0'}, {label: 'ERA5 events', value: '0'}, {label: 'Catalogue through', value: String(summary.catalogue_coverage?.[1] || '—').slice(0, 10)}]);
			drawVerificationMessage(state.verificationModels.size ? 'No verification cases satisfy these controls.' : 'Select one or more models.');
			setVerificationStatus(metric.lead && ['pod', 'far', 'csi'].includes(metricKey) ? summary.sampling.occurrence_policy : 'Track skill is conditional on passing the ERA5 event-match gate.');
			return;
		}
		const models = [...new Set(rows.map(row => row.model))], cases = rows.reduce((sum, row) => sum + Number(row.samples || 0), 0), events = Math.max(...rows.map(row => Number(row.eventCount || 0)));
		const caseLabel = ['pod', 'far', 'csi'].includes(metricKey) ? 'Forecast cycles' : metric.lead ? 'Lead cases' : 'Storm cases';
		const headline = metric.lower ? Math.min(...rows.map(row => row.value)) : Math.max(...rows.map(row => row.value));
		const headlineModel = rows.find(row => row.value === headline).model;
		setVerificationKpis([
			{label: 'Models plotted', value: String(models.length)}, {label: caseLabel, value: cases.toLocaleString('en-GB')},
			{label: 'Largest event sample', value: events.toLocaleString('en-GB')},
			{label: metric.lower ? 'Lowest plotted value' : 'Highest plotted value', value: `${summary.models[headlineModel] ? summary.models[headlineModel].label : headlineModel} · ${chartNumber(headline, metric.decimals)}${metric.unit === '%' ? '%' : ` ${metric.unit}`}`}
		]);
		const {canvas, context, width, height} = verificationCanvasContext();
		const left = width < 560 ? 55 : 64, right = 20, top = 45, bottom = metric.lead ? 43 : 72, plotWidth = Math.max(1, width - left - right), plotHeight = Math.max(1, height - top - bottom);
		const ink = getComputedStyle(root).getPropertyValue('--mla-ink').trim() || '#28211a', muted = getComputedStyle(root).getPropertyValue('--mla-muted').trim() || '#716b63', line = getComputedStyle(root).getPropertyValue('--mla-line').trim() || '#d8d0c4';
		let minimum = metric.signed ? Math.min(0, ...rows.map(row => row.value)) : 0, maximum = metric.unit === '%' ? 100 : Math.max(...rows.map(row => metric.lead ? Number(row.high || row.value) : Math.max(Math.abs(Number(row.low || row.value)), Math.abs(Number(row.high || row.value)))));
		if (metric.signed) { const magnitude = Math.max(Math.abs(minimum), Math.abs(maximum), .5) * 1.15; minimum = -magnitude; maximum = magnitude; } else maximum = Math.max(metric.unit === '%' ? 100 : 1, maximum * 1.12);
		const y = value => top + plotHeight * (1 - (Number(value) - minimum) / Math.max(.0001, maximum - minimum));
		context.font = '12px "effra", Effra, Arial, sans-serif'; context.strokeStyle = line; context.fillStyle = muted;
		for (let index = 0; index <= 4; index++) {
			const value = minimum + (maximum - minimum) * index / 4, yy = y(value); context.beginPath(); context.moveTo(left, yy); context.lineTo(width - right, yy); context.stroke();
			context.textAlign = 'right'; context.textBaseline = 'middle'; context.fillText(chartNumber(value, metric.decimals), left - 7, yy);
		}
		const hover = [];
		if (metric.lead) {
			const maxLead = Math.max(...rows.map(row => Number(row.lead))), x = value => left + Number(value) / Math.max(1, maxLead) * plotWidth;
			const ticks = Math.max(1, Math.min(6, Math.ceil(maxLead / 24)));
			for (let index = 0; index <= ticks; index++) { const lead = Math.round(maxLead * index / ticks / 6) * 6, xx = x(lead); context.beginPath(); context.moveTo(xx, top); context.lineTo(xx, top + plotHeight); context.stroke(); context.textAlign = 'center'; context.textBaseline = 'top'; context.fillText(`+${lead} h`, xx, top + plotHeight + 8); }
			models.forEach((model, modelIndex) => {
				const values = rows.filter(row => row.model === model).sort((a, b) => a.lead - b.lead), colour = modelTrackColour(model, (summary.models[model] || {}).colour);
				if (metricKey === 'position' && values.length > 1) { context.beginPath(); values.forEach((row, index) => index ? context.lineTo(x(row.lead), y(row.high)) : context.moveTo(x(row.lead), y(row.high))); for (let index = values.length - 1; index >= 0; index--) context.lineTo(x(values[index].lead), y(values[index].low)); context.closePath(); context.fillStyle = colourWithAlpha(colour, .1); context.fill(); }
				drawEvolutionLine(context, values.map(row => ({time: row.lead, value: row.value})), value => x(value), value => y(value), colour, [], true, 2.4, 1);
				for (const row of values) hover.push({x: x(row.lead), y: y(row.value), text: `${(summary.models[model] || {}).label || model} · +${row.lead} h · ${chartNumber(row.value, metric.decimals)}${metric.unit === '%' ? '%' : ` ${metric.unit}`} · n=${row.samples}`});
				context.fillStyle = colour; context.fillRect(left + modelIndex * Math.min(145, plotWidth / models.length), 13, 18, 3); context.fillStyle = ink; context.textAlign = 'left'; context.textBaseline = 'middle'; context.fillText((summary.models[model] || {}).label || model, left + 23 + modelIndex * Math.min(145, plotWidth / models.length), 15);
			});
		} else {
			const slot = plotWidth / rows.length, zero = y(0);
			rows.sort((a, b) => a.value - b.value).forEach((row, index) => {
				const centre = left + slot * (index + .5), barWidth = Math.min(52, slot * .62), colour = modelTrackColour(row.model, (summary.models[row.model] || {}).colour), yy = y(row.value);
				context.fillStyle = colourWithAlpha(colour, .78); context.fillRect(centre - barWidth / 2, Math.min(yy, zero), barWidth, Math.max(2, Math.abs(zero - yy)));
				context.fillStyle = ink; context.textAlign = 'center'; context.textBaseline = 'top'; context.save(); context.translate(centre, top + plotHeight + 8); context.rotate(-Math.PI / 5); context.fillText((summary.models[row.model] || {}).label || row.model, 0, 0); context.restore();
				hover.push({x: centre, y: yy, text: `${(summary.models[row.model] || {}).label || row.model} · ${chartNumber(row.value, metric.decimals)} ${metric.unit} · n=${row.samples}`});
			});
		}
		context.save(); context.translate(16, top + plotHeight / 2); context.rotate(-Math.PI / 2); context.textAlign = 'center'; context.fillStyle = ink; context.fillText(`${metric.label}${metric.unit === '%' ? ' (%)' : ` (${metric.unit})`}`, 0, 0); context.restore();
		canvas._verificationPoints = hover; canvas.setAttribute('aria-label', `${metric.label} for ${models.length} forecast models`);
		const conditional = [...state.verificationModels].some(model => (summary.sampling.event_conditioned_models || []).includes(model));
		setVerificationStatus(['pod', 'far', 'csi'].includes(metricKey)
			? summary.sampling.occurrence_policy
			: `${state.verificationCommon && metricKey === 'position' ? 'Common model–initialization–event cases · ' : ''}${conditional ? 'event-conditioned collections show conditional track skill · ' : ''}one storm-case vote per model run`);
	}

	async function drawForecastVerification(systemGroups, renderSerial) {
		const section = $('#mlaForecastVerificationPanel');
		section.hidden = state.mode !== 'archive';
		if (section.hidden) return;
		const group = selectedForecastGroup(systemGroups);
		const selectedAvailable = Boolean(group && selectedVerificationSeries(group).length);
		if (state.verificationView === 'selected' && !selectedAvailable && !state.isolateSystem) state.verificationView = 'archive';
		$('#mlaForecastVerificationSelected').disabled = !selectedAvailable;
		$('#mlaForecastVerificationSelected').setAttribute('aria-pressed', String(state.verificationView === 'selected'));
		$('#mlaForecastVerificationArchive').setAttribute('aria-pressed', String(state.verificationView === 'archive'));
		$('#mlaForecastVerificationControls').hidden = state.verificationView !== 'archive';
		if (state.verificationView === 'selected') { drawSelectedVerification(group); return; }
		if (!state.verificationSummary) {
			setVerificationKpis([{label: 'Models', value: '—'}, {label: 'Cases', value: '—'}, {label: 'ERA5 events', value: '—'}, {label: 'Catalogue through', value: '—'}]);
			drawVerificationMessage('Loading archive verification…');
			setVerificationStatus('Loading archive verification evidence.');
			ensureArchiveVerification().then(() => scheduleRender()).catch(error => {
				if (renderSerial !== state.renderSerial) return;
				drawVerificationMessage('Archive verification is temporarily unavailable.');
				setVerificationStatus(error.message || String(error));
			});
			return;
		}
		drawAggregateVerification(state.verificationSummary);
	}

	async function render() {
		const serial = ++state.renderSerial;
		drawBase();
		$('#mlaForecastWeatherKey').hidden = true;
		await drawWeather();
		if (serial !== state.renderSerial) return;
		await ensureArchiveNativeReanalyses();
		if (serial !== state.renderSerial) return;
		const systemGroups = forecastSystemGroups();
		const analysisCounts = drawTracks(systemGroups);
		await drawForecastEvolution(systemGroups, serial);
		if (serial !== state.renderSerial) return;
		await drawForecastVerification(systemGroups, serial);
		if (serial !== state.renderSerial) return;
		updateTimeLabel();
		const entries = displayEntries();
		const weatherNextTerms = $('#mlaForecastWeatherNextTerms');
		if (weatherNextTerms) weatherNextTerms.hidden = !entries.some(item => item.model.id === 'weathernext2');
		const mapStack = $('#mlaForecastMapStack');
		mapStack.dataset.zoom = state.mapZoom.toFixed(3);
		mapStack.dataset.centerLon = state.mapCenterLon.toFixed(3);
		mapStack.dataset.centerLat = state.mapCenterLat.toFixed(3);
		const status = entries.length
			? [`${entries.length} run${entries.length === 1 ? '' : 's'} loaded`, `${systemGroups.length} storm group${systemGroups.length === 1 ? '' : 's'}`]
			: [];
		if (state.isolateSystem) status.unshift('Focused system');
		if (state.mode !== 'latest') for (const source of state.analysisSources) {
			if (analysisCounts[source]) status.push(`${analysisCounts[source]} ${ANALYSIS_TRACKS[source].label} track${analysisCounts[source] === 1 ? '' : 's'}`);
			else if (source === 'era5' && era5CatalogueAvailable(currentValidTime() == null ? archiveTargetTime() : currentValidTime())) {
				status.push(state.isolateSystem && selectedForecastGroup(systemGroups) ? 'No matching ERA5 system' : 'No ERA5 systems active on this date');
			}
			else if (source !== 'era5' && nativeReanalysisAvailable(source, currentValidTime() == null ? archiveTargetTime() : currentValidTime())) {
				status.push(`No ${ANALYSIS_TRACKS[source].label} physical track active at this time`);
			}
		}
		$('#mlaForecastMapStatus').textContent = status.length ? status.join(' · ') : 'Forecast data not loaded.';
		$('#mlaForecastShowAllTracks').hidden = !state.isolateSystem;
		const runKey = $('#mlaForecastRunKey');
		runKey.hidden = entries.length < 2 && !entries.some(item => ensembleStatus(item.model, item.entry, item.payload));
		runKey.innerHTML = entries.map(item => {
			const status = ensembleStatus(item.model, item.entry, item.payload);
			const members = status ? `<strong class="${status.partial ? 'is-partial' : ''}">${esc(status.label)}</strong>` : '';
			return `<span><i style="--run-colour:${esc(runColour(item))}" aria-hidden="true"></i>${esc(evolutionRunLabel(item))}${members}</span>`;
		}).join('');
		const analysisKey = $('#mlaForecastAnalysisKey');
		const visibleAnalyses = [...state.analysisSources].filter(source => analysisCounts[source]);
		analysisKey.hidden = !visibleAnalyses.length;
		analysisKey.innerHTML = visibleAnalyses.map(source => `<span><i style="--analysis-colour:${ANALYSIS_TRACKS[source].colour}" aria-hidden="true"></i>${esc(ANALYSIS_TRACKS[source].label)} analysis</span>`).join('');
		writeForecastUrl();
	}

	let renderFrame = 0;
	function scheduleRender() {
		if (renderFrame) return;
		renderFrame = requestAnimationFrame(() => { renderFrame = 0; render(); });
	}

	function resizeAndRender() {
		if (!panel.hidden) render();
	}

	function pointSegmentDistanceSquared(px, py, x1, y1, x2, y2) {
		const dx = x2 - x1, dy = y2 - y1;
		const lengthSquared = dx * dx + dy * dy;
		if (!lengthSquared) return (px - x1) ** 2 + (py - y1) ** 2;
		const fraction = clamp(((px - x1) * dx + (py - y1) * dy) / lengthSquared, 0, 1);
		return (px - (x1 + fraction * dx)) ** 2 + (py - (y1 + fraction * dy)) ** 2;
	}

	function forecastSystemAt(clientX, clientY, touch, maximumDistance) {
		if (!displayEntries().length) return;
		const canvas = $('#mlaForecastTracks');
		const rectangle = canvas.getBoundingClientRect();
		const map = projection(rectangle.width, rectangle.height);
		let best = null;
		const focusedGroup = state.isolateSystem ? selectedForecastGroup() : null;
		const permitted = focusedGroup ? new Set(focusedGroup.items.map(systemItemKey)) : null;
		const clickX = clientX - rectangle.left, clickY = clientY - rectangle.top;
		for (const entry of displayEntries()) {
			const {model, payload, runKey} = entry;
			for (const system of payload.systems || []) {
				if (permitted && !permitted.has(`${runKey}:${system.id}`)) continue;
				const paths = forecastMapPaths(payload, system);
				let distanceSquared = Infinity;
				for (const path of [...paths.meanPaths, ...paths.memberPaths]) {
					const points = path.map(point => map.project(point[2], point[1]));
					for (const point of points) distanceSquared = Math.min(distanceSquared, (clickX - point[0]) ** 2 + (clickY - point[1]) ** 2);
					for (let index = 1; index < points.length; index++) distanceSquared = Math.min(
						distanceSquared,
						pointSegmentDistanceSquared(clickX, clickY, points[index - 1][0], points[index - 1][1], points[index][0], points[index][1])
					);
				}
				const distance = Math.sqrt(distanceSquared);
				if (!best || distance < best.distance) best = {model, payload, runKey, system, distance};
			}
		}
		const threshold = Number.isFinite(maximumDistance) ? maximumDistance : touch ? 25 : 18;
		return best && best.distance <= threshold ? best : null;
	}

	function clearForecastHover(redraw) {
		const changed = Boolean(state.hoveredSystemKey);
		state.hoveredSystemKey = '';
		const canvas = $('#mlaForecastTracks');
		canvas.style.cursor = 'grab';
		$('#mlaForecastMapTip').dataset.visible = 'false';
		if (changed && redraw) drawTracks(forecastSystemGroups());
	}

	function updateForecastHover(event) {
		if (state.mode !== 'latest' || event.pointerType === 'touch') { clearForecastHover(true); return; }
		const best = forecastSystemAt(event.clientX, event.clientY, false, 14);
		const key = best ? `${best.runKey}:${best.system.id}` : '';
		const changed = key !== state.hoveredSystemKey;
		state.hoveredSystemKey = key;
		const canvas = $('#mlaForecastTracks');
		canvas.style.cursor = best ? 'pointer' : 'grab';
		const tip = $('#mlaForecastMapTip');
		if (!best) {
			tip.dataset.visible = 'false';
		} else {
			const systemLabel = best.system.label || 'Forecast system';
			const members = Number(best.system.member_count || 1);
			tip.innerHTML = `<strong>${esc(systemLabel)}</strong><br>${esc(best.model.label)} · ${esc(compactCycleLabel(best.payload.cycle_utc))} initialization${members > 1 ? `<br>${members} ensemble members` : ''}`;
			const rectangle = $('#mlaForecastMapStack').getBoundingClientRect();
			tip.style.left = `${clamp(event.clientX - rectangle.left, 140, rectangle.width - 140)}px`;
			tip.style.top = `${clamp(event.clientY - rectangle.top, 60, rectangle.height - 18)}px`;
			tip.dataset.visible = 'true';
		}
		if (changed) drawTracks(forecastSystemGroups());
	}

	function selectSystemAt(event) {
		const best = forecastSystemAt(event.clientX, event.clientY, event.pointerType === 'touch');
		if (best) {
			const group = forecastSystemGroups().find(candidate => candidate.items.some(item => item.runKey === best.runKey && item.system.id === best.system.id));
			if (focusForecastGroup(group, best)) {
				writeForecastUrl();
				render();
			}
		}
	}

	function bindForecastEvolution() {
		const canvas = $('#mlaForecastEvolution');
		let dragging = false;
		function move(event) {
			const timeline = canvas._forecastTimeline;
			if (!timeline || !state.timelineTimes.length) return;
			const rectangle = canvas.getBoundingClientRect();
			const local = clamp(event.clientX - rectangle.left, timeline.left, timeline.right);
			const target = timeline.first + (local - timeline.left) / Math.max(1, timeline.right - timeline.left) * (timeline.last - timeline.first);
			let nearest = 0;
			for (let index = 1; index < state.timelineTimes.length; index++) if (Math.abs(state.timelineTimes[index] - target) < Math.abs(state.timelineTimes[nearest] - target)) nearest = index;
			state.leadIndex = nearest;
			$('#mlaForecastLead').value = nearest;
			scheduleRender();
		}
		canvas.addEventListener('pointerdown', event => {
			dragging = true;
			if (canvas.setPointerCapture) canvas.setPointerCapture(event.pointerId);
			move(event);
		});
		canvas.addEventListener('pointermove', event => { if (dragging) move(event); });
		canvas.addEventListener('pointerup', () => { dragging = false; });
		canvas.addEventListener('pointercancel', () => { dragging = false; });
	}

	function bindForecastMap() {
		const canvas = $('#mlaForecastTracks');
		const pointers = new Map();
		let drag = null;
		let pinch = null;
		let suppressTap = false;
		function pinchMetrics() {
			const points = [...pointers.values()].slice(0, 2);
			if (points.length < 2) return null;
			return {distance: Math.hypot(points[1].x - points[0].x, points[1].y - points[0].y), x: (points[0].x + points[1].x) / 2, y: (points[0].y + points[1].y) / 2};
		}
		canvas.addEventListener('pointerdown', event => {
			clearForecastHover(false);
			canvas.style.cursor = 'grabbing';
			pointers.set(event.pointerId, {x: event.clientX, y: event.clientY});
			if (pointers.size === 1) drag = {x: event.clientX, y: event.clientY, startX: event.clientX, startY: event.clientY, moved: false};
			if (pointers.size === 2) {
				const metrics = pinchMetrics();
				pinch = {distance: Math.max(1, metrics.distance), zoom: state.mapZoom};
				drag = null;
			}
			canvas.classList.add('is-dragging');
			if (canvas.setPointerCapture) canvas.setPointerCapture(event.pointerId);
		});
		canvas.addEventListener('pointermove', event => {
			if (pointers.has(event.pointerId)) pointers.set(event.pointerId, {x: event.clientX, y: event.clientY});
			if (pinch && pointers.size >= 2) {
				event.preventDefault();
				const metrics = pinchMetrics();
				const rectangle = canvas.getBoundingClientRect();
				setMapZoom(pinch.zoom * metrics.distance / pinch.distance, metrics.x - rectangle.left, metrics.y - rectangle.top);
				return;
			}
			if (!drag) { updateForecastHover(event); return; }
			const dx = event.clientX - drag.x;
			const dy = event.clientY - drag.y;
			if (Math.abs(event.clientX - drag.startX) + Math.abs(event.clientY - drag.startY) > 5) drag.moved = true;
			if (!drag.moved) return;
			event.preventDefault();
			const rectangle = canvas.getBoundingClientRect();
			const map = projection(rectangle.width, rectangle.height);
			state.mapCenterLon -= dx / map.scale;
			state.mapCenterLat += dy / map.scale;
			constrainMapView(rectangle.width, rectangle.height);
			drag.x = event.clientX; drag.y = event.clientY;
			scheduleRender();
		});
		canvas.addEventListener('pointerup', event => {
			const wasPinching = Boolean(pinch);
			const moved = Boolean(drag && drag.moved);
			pointers.delete(event.pointerId);
			if (wasPinching) {
				suppressTap = true; pinch = null;
				const remaining = [...pointers.values()][0];
				drag = remaining ? {x: remaining.x, y: remaining.y, startX: remaining.x, startY: remaining.y, moved: false} : null;
				if (!pointers.size) { canvas.classList.remove('is-dragging'); canvas.style.cursor = 'grab'; }
				return;
			}
			drag = null;
			canvas.classList.remove('is-dragging');
			canvas.style.cursor = 'grab';
			if (suppressTap) { suppressTap = false; return; }
			if (!moved) selectSystemAt(event);
		});
		canvas.addEventListener('pointercancel', event => { pointers.delete(event.pointerId); drag = null; pinch = null; canvas.classList.remove('is-dragging'); canvas.style.cursor = 'grab'; });
		canvas.addEventListener('pointerleave', () => { if (!drag) clearForecastHover(true); });
		canvas.addEventListener('wheel', event => {
			event.preventDefault();
			const rectangle = canvas.getBoundingClientRect();
			setMapZoom(state.mapZoom * (event.deltaY < 0 ? 1.22 : 1 / 1.22), event.clientX - rectangle.left, event.clientY - rectangle.top);
		}, {passive: false});
		canvas.addEventListener('dblclick', event => {
			event.preventDefault();
			const rectangle = canvas.getBoundingClientRect();
			setMapZoom(state.mapZoom * 1.65, event.clientX - rectangle.left, event.clientY - rectangle.top);
		});
		$('#mlaForecastZoomIn').addEventListener('click', () => setMapZoom(state.mapZoom * 1.35));
		$('#mlaForecastZoomOut').addEventListener('click', () => setMapZoom(state.mapZoom / 1.35));
		$('#mlaForecastZoomReset').addEventListener('click', resetMapView);
		$('#mlaForecastShowAllTracks').addEventListener('click', () => { state.isolateSystem = false; state.selectedGroupKeys.clear(); render(); });
	}

	bindArchiveFilters();
	$('#mlaForecastModeLatest').addEventListener('click', () => setMode('latest'));
	$('#mlaForecastModeArchive').addEventListener('click', () => setMode('archive'));
	$('#mlaForecastVerificationSelected').addEventListener('click', () => {
		if ($('#mlaForecastVerificationSelected').disabled) return;
		state.verificationView = 'selected'; persistPreferences(); render();
	});
	$('#mlaForecastVerificationArchive').addEventListener('click', () => {
		state.verificationView = 'archive'; persistPreferences(); render();
	});
	$('#mlaForecastVerificationMetric').addEventListener('change', event => {
		state.verificationMetric = event.target.value; persistPreferences(); render();
	});
	$('#mlaForecastVerificationGeneration').addEventListener('change', event => {
		state.verificationGeneration = event.target.value; persistPreferences(); render();
	});
	$('#mlaForecastVerificationCommon').addEventListener('change', event => {
		state.verificationCommon = event.target.checked; persistPreferences(); render();
	});
	$('#mlaForecastVerificationModels').addEventListener('change', event => {
		const input = event.target.closest('input[type="checkbox"]');
		if (!input) return;
		if (input.checked) state.verificationModels.add(input.value); else state.verificationModels.delete(input.value);
		state.hasVerificationModelPreference = true; persistPreferences(); render();
	});
	$('#mlaForecastVerificationChart').addEventListener('pointermove', event => {
		const canvas = $('#mlaForecastVerificationChart'), points = canvas._verificationPoints || [];
		if (!points.length) return;
		const rectangle = canvas.getBoundingClientRect(), x = event.clientX - rectangle.left, y = event.clientY - rectangle.top;
		const nearest = points.map(point => ({point, distance: Math.hypot(point.x - x, point.y - y)})).sort((a, b) => a.distance - b.distance)[0];
		if (nearest && nearest.distance <= 28) $('#mlaForecastVerificationStatus').textContent = nearest.point.text;
		else $('#mlaForecastVerificationStatus').textContent = $('#mlaForecastVerificationStatus').dataset.baseStatus || '';
	});
	$('#mlaForecastVerificationChart').addEventListener('pointerleave', () => {
		const node = $('#mlaForecastVerificationStatus'); node.textContent = node.dataset.baseStatus || '';
	});
	$('#mlaForecastArchiveReset').addEventListener('click', resetArchive);
	$('#mlaForecastRetry').addEventListener('click', () => initialise(true));
	$('#mlaForecastModelChecks').addEventListener('change', event => {
		const input = event.target.closest('input[type="checkbox"]');
		if (!input) return;
		if (input.checked) {
			state.selectedModels.add(input.value);
			if (modelDefinition(input.value).kind === 'ensemble') setShowMembers(true);
		} else state.selectedModels.delete(input.value);
		state.hasModelPreference = true;
		clearForecastSelection();
		populateInitializationControls();
		persistPreferences();
		loadSelectedModels();
	});
	$('#mlaForecastInitialization').addEventListener('change', event => {
		state.initialization = event.target.value;
		updateLatestMemberCounts();
		clearForecastSelection();
		state.leadIndex = 0;
		persistPreferences();
		loadSelectedModels();
	});
	$('#mlaForecastWeather').addEventListener('change', async event => { state.weather = event.target.value; populateWeatherModels(); await loadWeatherForSelection(); await render(); });
	$('#mlaForecastWeatherModel').addEventListener('change', async event => { state.weatherModel = event.target.value; await loadWeatherForSelection(); await render(); });
	$('#mlaForecastArchiveWeather').addEventListener('change', async event => { state.weather = event.target.value; populateWeatherModels(); await loadWeatherForSelection(); await render(); });
	$('#mlaForecastArchiveWeatherModel').addEventListener('change', async event => { state.weatherModel = event.target.value; await loadWeatherForSelection(); await render(); });
	$('#mlaForecastMembers').addEventListener('change', event => { setShowMembers(event.target.checked); render(); });
	$('#mlaForecastArchiveMembers').addEventListener('change', event => { setShowMembers(event.target.checked); render(); });
	$('#mlaForecastEvolutionSystem').addEventListener('change', event => {
		const group = forecastSystemGroups().find(candidate => candidate.key === event.target.value);
		if (focusForecastGroup(group)) {
			writeForecastUrl();
		}
		render();
	});
	$('#mlaForecastLead').addEventListener('input', event => { state.leadIndex = Number(event.target.value); scheduleRender(); });
	$('#mlaForecastPrevious').addEventListener('click', () => { state.leadIndex = Math.max(0, state.leadIndex - 1); $('#mlaForecastLead').value = state.leadIndex; render(); });
	$('#mlaForecastNext').addEventListener('click', () => { if (!state.timelineTimes.length) return; state.leadIndex = Math.min(state.timelineTimes.length - 1, state.leadIndex + 1); $('#mlaForecastLead').value = state.leadIndex; render(); });
	$('#mlaForecastArchiveDate').addEventListener('change', event => {
		state.archiveCycle = '';
		if (parseArchiveTarget($('#mlaForecastArchiveSearch').value)) $('#mlaForecastArchiveSearch').value = '';
		state.archiveDate = event.target.value;
		state.archiveMonth = state.archiveDate ? state.archiveDate.slice(0, 7) : state.archiveMonth;
		state.archiveEntry = null;
		persistPreferences();
		populateArchive(false);
	});
	$('#mlaForecastArchiveHour').addEventListener('change', event => {
		state.archiveCycle = '';
		if (parseArchiveTarget($('#mlaForecastArchiveSearch').value)) $('#mlaForecastArchiveSearch').value = '';
		state.archiveHour = event.target.value;
		state.archiveEntry = null;
		persistPreferences();
		populateArchive(false);
	});
	$('#mlaForecastCalendarMonth').addEventListener('change', event => {
		state.archiveMonth = event.target.value;
		renderArchiveCalendar();
	});
	$('#mlaForecastCalendarPrevious').addEventListener('click', () => {
		const months = archiveMonths();
		const index = months.indexOf(state.archiveMonth);
		if (index > 0) state.archiveMonth = months[index - 1];
		renderArchiveCalendar();
	});
	$('#mlaForecastCalendarNext').addEventListener('click', () => {
		const months = archiveMonths();
		const index = months.indexOf(state.archiveMonth);
		if (index >= 0 && index + 1 < months.length) state.archiveMonth = months[index + 1];
		renderArchiveCalendar();
	});
	$('#mlaForecastCalendarDays').addEventListener('click', event => {
		const button = event.target.closest('[data-forecast-calendar-date]');
		if (!button || button.disabled) return;
		state.archiveCycle = '';
		if (parseArchiveTarget($('#mlaForecastArchiveSearch').value)) $('#mlaForecastArchiveSearch').value = '';
		state.archiveDate = button.dataset.forecastCalendarDate;
		state.archiveMonth = state.archiveDate.slice(0, 7);
		state.archiveHour = chooseArchiveHour(state.archiveDate);
		state.archiveEntry = null;
		$('#mlaForecastArchiveDate').value = state.archiveDate;
		$('#mlaForecastArchiveHour').value = state.archiveHour;
		persistPreferences();
		populateArchive(false);
	});
	$('#mlaForecastArchiveSearch').addEventListener('input', () => {
		state.archiveCycle = '';
		state.archiveDate = '';
		state.archiveEntry = null;
		clearTimeout(state.archiveSearchTimer);
		state.archiveSearchTimer = setTimeout(() => populateArchive(false), 250);
	});
	$('#mlaForecastArchiveResults').addEventListener('click', event => {
		if (event.target.closest('[data-forecast-archive-clear]')) { clearArchiveRuns(); return; }
		const analysisButton = event.target.closest('[data-forecast-analysis-source]');
		if (analysisButton) {
			if (analysisButton.disabled) return;
			const source = analysisButton.dataset.forecastAnalysisSource;
			if (state.analysisSources.has(source)) state.analysisSources.delete(source); else state.analysisSources.add(source);
			persistPreferences();
			configureTimeline(Boolean(displayEntries().length), archiveTargetTime());
			populateArchive(false);
			render();
			return;
		}
		const button = event.target.closest('[data-forecast-archive-run]');
		if (!button) return;
		const key = button.dataset.forecastArchiveRun;
		if (state.archiveSelected.has(key)) { removeArchiveRun(key); return; }
		const entry = archiveEntries().find(item => `${item.model}:${item.cycle}` === key);
		if (entry) loadArchive(entry);
	});
	bindForecastMap();
	bindForecastEvolution();
	let atlasContextApplied = false;
	window.addEventListener('mla:forecast-visible', event => {
		const detail = event.detail || {};
		const parameters = new URLSearchParams(location.search);
		if (!atlasContextApplied && !parameters.has('fmode') && parameters.has('system') && String(detail.system || '') === parameters.get('system')) {
			atlasContextApplied = applyAtlasArchiveContext(detail);
		}
		initialise();
	});
	window.addEventListener('mla:open-forecast-archive', event => {
		state.archiveModels.clear();
		state.archiveCycle = '';
		const detail = event.detail || {};
		if (/^\d{4}-\d{2}-\d{2}$/.test(detail.date || '')) {
			state.archiveDate = detail.date;
			state.archiveMonth = detail.date.slice(0, 7);
		}
		if (['00', '06', '12', '18'].includes(detail.hour)) state.archiveHour = detail.hour;
		if (typeof detail.query === 'string') $('#mlaForecastArchiveSearch').value = detail.query;
		state.archiveEntry = null;
		state.archiveSelected.clear();
		clearForecastSelection();
		persistPreferences();
		const alreadyArchive = state.mode === 'archive';
		setMode('archive');
		if (state.initialised && alreadyArchive) ensureArchiveManifest().then(() => populateArchive(true)).catch(error => {
			notice(`Forecast archive is unavailable: ${error.message || error}`, 'flag', true);
		});
	});
	window.addEventListener('resize', () => { clearTimeout(state.resizeTimer); state.resizeTimer = setTimeout(resizeAndRender, 120); });

	const parameters = new URLSearchParams(location.search);
	const hasForecastState = parameters.has('fmode');
	if (['archive', 'tigge'].includes(parameters.get('fmode'))) state.mode = 'archive';
	else if (parameters.get('fmode') === 'latest') state.mode = 'latest';
	if (hasForecastState) {
		const models = parameters.get('fmodels');
		if (models != null) {
			state.selectedModels = new Set(models === 'none' ? [] : models.split(',').filter(model => OPERATIONAL_MODEL_ORDER.includes(model)));
			state.hasModelPreference = true;
		}
		const analyses = parameters.get('fanalysis');
		if (analyses != null) state.analysisSources = new Set(analyses === 'none' ? [] : analyses.split(',').filter(source => Object.hasOwn(ANALYSIS_TRACKS, source)));
		state.archiveModels = new Set((parameters.get('famod') || '').split(',').filter(id => /^[a-z0-9-]+$/.test(id)));
		state.archiveCycle = /^\d{10}$/.test(parameters.get('facycle') || '') ? parameters.get('facycle') : '';
		state.initialization = /^\d{10}$/.test(parameters.get('finit') || '') ? parameters.get('finit') : 'latest';
		state.showMembers = parameters.get('fmembers') === '1';
		state.isolateSystem = parameters.get('ffocus') === '1';
		state.weather = ['none', 'vorticity', 'precipitation'].includes(parameters.get('fweather')) ? parameters.get('fweather') : 'none';
		state.weatherModel = parameters.get('fweather_run') || '';
		const runs = parameters.get('fruns');
		state.requestedArchiveRuns = runs === 'none' ? new Set() : runs ? new Set(runs.split(',').filter(Boolean)) : null;
		const selected = parameters.get('fsystem') || '';
		const separator = selected.lastIndexOf('~');
		if (separator > 0 && separator < selected.length - 1) state.requestedSystem = {runKey: selected.slice(0, separator), systemId: selected.slice(separator + 1)};
		const groupKeys = (parameters.get('fgroup') || '').split(',').map(systemKeyFromToken).filter(Boolean);
		if (groupKeys.length) {
			state.selectedGroupKeys = new Set(groupKeys);
			state.isolateSystem = true;
		}
		const requestedValid = Date.parse(`${parameters.get('fvalid') || ''}:00:00Z`);
		if (Number.isFinite(requestedValid)) state.requestedValidTime = requestedValid;
		const zoom = Number(parameters.get('fzoom'));
		if (parameters.has('fzoom') && Number.isFinite(zoom)) state.mapZoom = clamp(zoom, 1, 14);
		const centre = (parameters.get('fcentre') || '').split(',').map(Number);
		if (centre.length === 2 && centre.every(Number.isFinite)) {
			state.mapCenterLon = clamp(centre[0], DOMAIN.west, DOMAIN.east);
			state.mapCenterLat = clamp(centre[1], DOMAIN.south, DOMAIN.north);
		}
		if (['selected', 'archive'].includes(parameters.get('fverify'))) state.verificationView = parameters.get('fverify');
		if (Object.hasOwn(VERIFICATION_METRICS, parameters.get('fvmetric') || '')) state.verificationMetric = parameters.get('fvmetric');
		if (['latest', 'all'].includes(parameters.get('fvgeneration'))) state.verificationGeneration = parameters.get('fvgeneration');
		state.verificationCommon = parameters.get('fvcommon') === '1';
		if (parameters.has('fvmodels')) {
			state.verificationModels = new Set((parameters.get('fvmodels') || '').split(',').filter(Boolean));
			state.hasVerificationModelPreference = true;
		}
		$('#mlaForecastArchiveSearch').value = parameters.get('fquery') || '';
	}
	const requestedArchiveDate = parameters.get('fdate');
	if (/^\d{4}-\d{2}-\d{2}$/.test(requestedArchiveDate || '')) {
		state.archiveDate = requestedArchiveDate;
		state.archiveMonth = requestedArchiveDate.slice(0, 7);
	}
	if (['00', '06', '12', '18'].includes(parameters.get('fhour'))) state.archiveHour = parameters.get('fhour');
	$('#mlaForecastVerificationMetric').value = state.verificationMetric;
	$('#mlaForecastVerificationGeneration').value = state.verificationGeneration;
	$('#mlaForecastVerificationCommon').checked = state.verificationCommon;
	syncModeControls();
	persistPreferences();
})();
