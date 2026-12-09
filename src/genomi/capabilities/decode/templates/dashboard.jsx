    // All evidence comes from the decode pipeline via window.__GENOMI_DASHBOARD__.
    // Anything below this line is presentation/layout only — no genome data is
    // prefilled in the template.
    const TWEAK_DEFAULTS = { accentColor: 'green', showSupport: true, compactCards: false };

    const EV = window.__GENOMI_DASHBOARD__ || {};
    const GENOME_SUMMARY = EV.overview || null;
    const VARIANTS_DATA = Array.isArray(EV.variants) ? EV.variants : null;
    const PGX_DATA = Array.isArray(EV.pgx) ? EV.pgx : null;
    const PRS_DATA = Array.isArray(EV.risk) ? EV.risk : null;
    const ANCESTRY_DATA = EV.ancestry || null;
    const NUTRI_DATA = Array.isArray(EV.nutrigenomics) ? EV.nutrigenomics : null;
    const HEALTH_DATA = Array.isArray(EV.health_markers) ? EV.health_markers : null;
    const VARIANTS_ALL_DATA = Array.isArray(EV.variants_all) ? EV.variants_all : null;
    const DASHBOARD_META = EV.__dashboard || {};
    const UNAVAILABLE_PANELS = Array.isArray(DASHBOARD_META.unavailablePanels) ? DASHBOARD_META.unavailablePanels : [];

    const RENDERED_AT = DASHBOARD_META.renderedAt || '';

    const NAV_ITEMS = [
      { id: 'overview', label: 'Overview', icon: '◫', section: 'Dashboard', panel: 'overview' },
      { id: 'variants', label: 'Variants', icon: '◇', section: 'Dashboard', panel: 'variants' },
      { id: 'pharmacogenomics', label: 'Medication Response', icon: '◉', section: 'Genomics', panel: 'pgx' },
      { id: 'health', label: 'Health Markers', icon: '◍', section: 'Genomics', panel: 'health_markers' },
      { id: 'risk', label: 'Risk Review', icon: '◈', section: 'Genomics', panel: 'risk' },
      { id: 'ancestry', label: 'Ancestry', icon: '◎', section: 'Genomics', panel: 'ancestry' },
      { id: 'nutrigenomics', label: 'Nutrigenomics', icon: '◆', section: 'Genomics', panel: 'nutrigenomics' },
    ];

    // Keep unavailable panels navigable so partial renders and cleared updates
    // stay visible inside the dashboard.
    const AVAILABLE_NAV = NAV_ITEMS;

    const ACCENT_MAP = {
      green: { primary: '#10b981', glow: '#10b98120' },
      blue: { primary: '#3b82f6', glow: '#3b82f620' },
      purple: { primary: '#8b5cf6', glow: '#8b5cf620' },
      amber: { primary: '#f59e0b', glow: '#f59e0b20' },
    };

    function unavailablePanel(panel) {
      return UNAVAILABLE_PANELS.find(item => item && item.panel === panel) || null;
    }

    function unavailableLabel(state) {
      const labels = {
        not_selected: 'Ready to add',
        blocked_position_aware_export: 'Export required',
        missing_scores: 'Score setup ready',
        insufficient_overlap: 'More markers required',
        running: 'Running',
        failed: 'Refresh required',
        blocked_setup: 'Setup required',
        source_unavailable: 'Source reconnect required',
        out_of_scope: 'Different input required',
        checked_empty: 'Review complete',
        no_pharmcat_results: 'Medication review complete',
        no_renderable_evidence: 'Assessment ready',
      };
      return labels[state] || labels.no_renderable_evidence;
    }

    function unavailableMessage(item) {
      const state = item && item.state;
      const messages = {
        not_selected: 'Add this category during the next dashboard refresh.',
        blocked_position_aware_export: 'Broad medication-response rendering becomes available with a position-aware Active Genome Index export that preserves reference and uncalled loci.',
        missing_scores: 'Install or import PGS Catalog scores to add calibrated polygenic results.',
        insufficient_overlap: 'A larger set of overlapping ancestry markers will support reference-neighbor context.',
        running: item && item.job_id ? `This category is still running in background job ${item.job_id}. Refresh the dashboard after the job completes.` : 'This category is still running in the background. Refresh the dashboard after it completes.',
        failed: item && item.error && item.error.message ? `Refresh this category after resolving: ${item.error.message}` : 'Refresh this category to complete its evidence display.',
        blocked_setup: 'Complete the required setup to render this category.',
        source_unavailable: 'Reconnect the category source and refresh the dashboard.',
        out_of_scope: 'Use a supported genome input to render this category.',
        checked_empty: 'Genomi completed this category review across the consulted scope with zero display rows.',
        no_pharmcat_results: 'Genomi completed the medication-response review with zero PharmCAT display rows.',
        no_renderable_evidence: 'Run or refresh this category to add display-ready evidence.',
      };
      return messages[state] || messages.no_renderable_evidence;
    }

    function EmptyPanel({ title, panel }) {
      const unavailable = unavailablePanel(panel);
      const isUnassessedPgx = panel === 'pgx' && (!unavailable || ['not_selected', 'no_renderable_evidence'].includes(unavailable.state));
      return (
        <div className="view-content">
          <div className="view-header">
            <div>
              <h2 className="view-title">{title}</h2>
              <p className="view-subtitle">{isUnassessedPgx ? 'Assessment ready to run' : unavailableLabel(unavailable && unavailable.state)}</p>
            </div>
          </div>
          <div className="card">
            <div className="card-header"><span>{isUnassessedPgx ? 'What this means' : title}</span></div>
            <div className="empty-body">
              {isUnassessedPgx
                ? 'Run the medication-response analysis to add reviewed gene–drug results to this dashboard.'
                : unavailableMessage(unavailable)}
            </div>
          </div>
        </div>
      );
    }

    function HighlightCard({ title, onNav, children }) {
      return (
        <div className="card">
          <div className="card-header">
            <span>{title}</span>
            {onNav && (
              <span className="highlight-link" onClick={onNav}>View →</span>
            )}
          </div>
          <div className="card-body">{children}</div>
        </div>
      );
    }

    function OverviewView({ onNav }) {
      if (!GENOME_SUMMARY) return <EmptyPanel title="Overview" panel="overview" />;
      const gs = GENOME_SUMMARY;
      const variantCount = gs.variantCount != null ? Number(gs.variantCount).toLocaleString() : '-';
      const variantCountLabel = gs.variantCountLabel || 'Variants Indexed';
      const gq = gs.genotypeQuality != null ? `${gs.genotypeQuality}%` : '-';
      const gqSub = gs.meanDepth != null
        ? `${gs.meanDepth}× mean depth`
        : (gs.genotypeQuality != null ? 'variants marked PASS' : '');
      const sources = Array.isArray(gs.sourceCoverage) ? gs.sourceCoverage : [];
      const sampleLabel = gs.sampleName || (gs.sampleId && !String(gs.sampleId).includes('sha256-') ? gs.sampleId : null);

      const _varHiSrc = VARIANTS_DATA || VARIANTS_ALL_DATA;
      const variantsHi = _varHiSrc && _varHiSrc.length > 0 ? _varHiSrc.slice(0, 3) : null;
      const pgxHi = PGX_DATA && PGX_DATA.length > 0 ? PGX_DATA.slice(0, 3) : null;
      const riskHi = PRS_DATA && PRS_DATA.length > 0 ? PRS_DATA.slice(0, 3) : null;
      const ancestryHi = ANCESTRY_DATA && ANCESTRY_DATA.closestSuperpopulation && ANCESTRY_DATA.closestPopulation ? ANCESTRY_DATA : null;
      const nutriHi = NUTRI_DATA && NUTRI_DATA.length > 0 ? NUTRI_DATA.slice(0, 3) : null;
      const healthHi = HEALTH_DATA && HEALTH_DATA.length > 0 ? healthMarkerConditions(HEALTH_DATA) : null;

      const anyHighlights = !!(variantsHi || pgxHi || riskHi || ancestryHi || nutriHi || healthHi);

      return (
        <div className="view-content">
          <div className="view-header">
            <div>
              <h2 className="view-title">Overview</h2>
              <p className="view-subtitle">
                Active Genome Index{sampleLabel ? ` · ${sampleLabel}` : ''}
                {gs.genomeBuild ? ` · ${gs.genomeBuild}` : ''}
              </p>
            </div>
            <div className="header-badge">
              <span style={{ width: 7, height: 7, borderRadius: '50%', background: '#10b981' }} />
              <span style={{ color: '#10b981', fontSize: 12, fontWeight: 600 }}>Index Active</span>
            </div>
          </div>

          <div className="stats-grid">
            <div className="stat-card"><div className="stat-value" style={{ color: '#10b981' }}>{variantCount}</div><div className="stat-label">{variantCountLabel}</div><div className="stat-sub">{gs.genomeSource || ''}</div></div>
            <div className="stat-card"><div className="stat-value" style={{ color: '#3b82f6' }}>{gs.genomeBuild || '-'}</div><div className="stat-label">Genome Build</div><div className="stat-sub">{gs.parsedAt || ''}</div></div>
            {gs.genotypeQuality != null
              ? <div className="stat-card"><div className="stat-value" style={{ color: '#8b5cf6' }}>{gq}</div><div className="stat-label">Callset QC</div><div className="stat-sub">{gqSub}</div></div>
              : <div className="stat-card"><div className="stat-value" style={{ color: '#8b5cf6', fontSize: 14, paddingTop: 4 }}>{gs.pipeline || gs.genomeSource || '-'}</div><div className="stat-label">Variant Caller</div><div className="stat-sub">{gs.contig_count != null ? `${Number(gs.contig_count).toLocaleString()} contigs` : ''}</div></div>
            }
            <div className="stat-card"><div className="stat-value" style={{ color: '#f59e0b', fontSize: PGX_DATA ? 26 : 14 }}>{PGX_DATA ? PGX_DATA.length : 'Assessment ready'}</div><div className="stat-label">Medication Response</div><div className="stat-sub">{PGX_DATA ? `${PGX_DATA.filter(d => d.readiness === 'needs_clinical_confirmation').length} require confirmation` : 'Run a medication-response analysis'}</div></div>
          </div>

          {sources.length > 0 && (
            <div className="card" style={{ marginBottom: 20 }}>
              <div className="card-header"><span>Source Coverage</span></div>
              <div className="card-body">
                <div className="source-grid">
                  {sources.map((src, i) => (
                    <div key={i} className="source-item">
                      <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                        <span style={{ color: '#e5e5e5', fontSize: 13, fontWeight: 600 }}>{src.name || 'unknown source'}</span>
                        <span className="badge" style={{ background: '#10b98118', color: '#10b981', borderColor: '#10b98130' }}>{reviewTypeLabel(src.coverageState || 'data_returned')}</span>
                      </div>
                      <div style={{ display: 'flex', justifyContent: 'space-between', marginTop: 6, color: '#555', fontSize: 11 }}>
                        <span>{src.percent != null ? `${src.percent}%` : ''}</span>
                      </div>
                    </div>
                  ))}
                </div>
              </div>
            </div>
          )}

          {anyHighlights && (
            <div className="two-col">
              {variantsHi && (
                <HighlightCard title="ClinVar matches to review" onNav={onNav ? () => onNav('variants') : null}>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
                    {variantsHi.map((v, i) => {
                      const sc = v.clinvarSignificance ? sigBadgeStyle(v.clinvarSignificance) : null;
                      return (
                        <div key={v.rsid || i} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                          <div style={{ display: 'flex', alignItems: 'baseline', gap: 8 }}>
                            <span className="mono-text" style={{ color: '#e5e5e5', fontSize: 12 }}>{v.rsid || '-'}</span>
                            {v.gene && <span style={{ color: '#3b82f6', fontWeight: 600, fontSize: 12 }}>{v.gene}</span>}
                          </div>
                          {sc && (
                            <span className="badge" style={{ alignSelf: 'flex-start', background: sc.bg, color: sc.fg, borderColor: sc.border }}>{v.clinvarSignificance.replace(/_/g, ' ')}</span>
                          )}
                          {v.conditionShort && <span style={{ color: '#777', fontSize: 10 }}>{conciseEvidenceLabel(v.conditionShort)}</span>}
                        </div>
                      );
                    })}
                    <span style={{ color: '#555', fontSize: 10, lineHeight: 1.5 }}>Database labels for review; clinical context establishes relevance.</span>
                  </div>
                </HighlightCard>
              )}
              {pgxHi && (
                <HighlightCard title="Pharmacogenomics" onNav={onNav ? () => onNav('pharmacogenomics') : null}>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
                    {pgxHi.map((d, i) => {
                      const ic = PGX_IMPACT_COLORS[d.impact] || '#666';
                      return (
                        <div key={pgxRowKey(d, i)} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                          <div style={{ display: 'flex', alignItems: 'baseline', gap: 8 }}>
                            <span style={{ color: '#e5e5e5', fontWeight: 600, fontFamily: 'var(--mono)', fontSize: 13 }}>{d.gene || '-'}</span>
                            <span className="mono-text" style={{ fontSize: 12 }}>{d.diplotype || ''}</span>
                          </div>
                          {d.phenotype && (
                            <span className="badge" style={{ alignSelf: 'flex-start', background: ic + '18', color: ic, borderColor: ic + '30' }}>{d.phenotype}</span>
                          )}
                        </div>
                      );
                    })}
                  </div>
                </HighlightCard>
              )}
              {riskHi && (
                <HighlightCard title="Risk Review" onNav={onNav ? () => onNav('risk') : null}>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 12 }}>
                    {riskHi.map((d, i) => {
                      if (!isPrsRow(d)) {
                        return (
                          <div key={d.group_id || d.candidate_id || d.trait || i} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                            <span style={{ color: '#e5e5e5', fontSize: 13, fontWeight: 600 }}>{riskReviewLabel(d)}</span>
                            <div style={{ display: 'flex', alignItems: 'center', gap: 8, flexWrap: 'wrap' }}>
                              <span className="badge" style={{ background: '#3b82f618', color: '#3b82f6', borderColor: '#3b82f630', fontSize: 10 }}>{reviewTypeLabel(d.group_type || d.row_type)}</span>
                              {Array.isArray(d.missing_interpretation_gates) && d.missing_interpretation_gates.length > 0 && (
                                <span style={{ color: '#555', fontSize: 10 }}>{d.missing_interpretation_gates.length} interpretation checks pending</span>
                              )}
                            </div>
                          </div>
                        );
                      }
                      return (
                        <div key={d.trait || i} style={{ display: 'flex', flexDirection: 'column', gap: 4 }}>
                          <span style={{ color: '#e5e5e5', fontSize: 13, fontWeight: 600 }}>{d.trait || '-'}</span>
                          <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                            {d.percentile != null ? (
                              <span className="badge" style={{ background: prsLevel(d.percentile).color + '18', color: prsLevel(d.percentile).color, borderColor: prsLevel(d.percentile).color + '30', fontSize: 10 }}>{d.percentile}th pct</span>
                            ) : (
                              <span className="badge" style={{ background: '#66666618', color: '#888', borderColor: '#66666630', fontSize: 10 }}>calculated · calibration pending</span>
                            )}
                          </div>
                          {d.overlap && <span style={{ color: '#555', fontSize: 10 }}>{d.overlap}</span>}
                        </div>
                      );
                    })}
                  </div>
                </HighlightCard>
              )}
              {ancestryHi && (
                <HighlightCard title="Ancestry" onNav={onNav ? () => onNav('ancestry') : null}>
                  <div style={{ color: '#666', fontSize: 10, textTransform: 'uppercase', letterSpacing: '0.05em' }}>Closest reference match</div>
                  <div style={{ color: SUPERPOP_COLORS[ancestryHi.closestSuperpopulation.label] || '#e5e5e5', fontSize: 20, fontWeight: 800, marginTop: 3 }}>
                    {POP_LABELS[ancestryHi.closestSuperpopulation.label] || ancestryHi.closestSuperpopulation.label || '-'}
                  </div>
                  <div style={{ color: '#aaa', fontSize: 12, marginTop: 8 }}>
                    Closest named group: <strong style={{ color: '#e5e5e5' }}>{POP_LABELS[ancestryHi.closestPopulation.label] || ancestryHi.closestPopulation.label || '-'}</strong>
                  </div>
                  <div style={{ color: '#555', fontSize: 10, marginTop: 10, lineHeight: 1.5 }}>Reference-dataset comparison; ancestry percentages use a different method.</div>
                </HighlightCard>
              )}
              {healthHi && (
                <HighlightCard title="Health markers" onNav={onNav ? () => onNav('health') : null}>
                  <div style={{ color: '#e5e5e5', fontSize: 18, fontWeight: 700 }}>
                    {healthHi.filter(c => c.finding === 'found').length} of {healthHi.length} conditions with an effect allele
                  </div>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 6, marginTop: 10 }}>
                    {healthHi.filter(c => c.finding === 'found').slice(0, 3).map(c => (
                      <div key={c.id} style={{ color: '#aaa', fontSize: 12, lineHeight: 1.5 }}>
                        {c.condition}{c.haplotype ? ` · ${c.haplotype}` : ''}
                      </div>
                    ))}
                  </div>
                  <div style={{ color: '#555', fontSize: 10, marginTop: 10, lineHeight: 1.5 }}>One factor each, not a diagnosis. Markers that could not be read are unknown, not absent.</div>
                </HighlightCard>
              )}
              {nutriHi && (
                <HighlightCard title="Nutrition marker reference" onNav={onNav ? () => onNav('nutrigenomics') : null}>
                  <div style={{ color: '#e5e5e5', fontSize: 18, fontWeight: 700 }}>{NUTRI_DATA.length} researched markers</div>
                  <div style={{ color: '#888', fontSize: 12, lineHeight: 1.55, marginTop: 8 }}>Background research is available; personal interpretation begins after matching these markers to your genotype.</div>
                </HighlightCard>
              )}
            </div>
          )}
        </div>
      );
    }

    function sigBadgeStyle(sig) {
      const s = (sig || '').toLowerCase();
      if (s.includes('conflicting'))   return { bg: '#f59e0b18', fg: '#f59e0b', border: '#f59e0b30' };
      if (s.includes('benign'))        return { bg: '#10b98118', fg: '#10b981', border: '#10b98130' };
      if (s.includes('uncertain') || s.includes('vus')) return { bg: '#66666618', fg: '#888888', border: '#66666630' };
      // LP-only: starts with "likely pathogenic"
      if (s.startsWith('likely_pathogenic') || s.startsWith('likely pathogenic'))
        return { bg: '#f59e0b18', fg: '#f59e0b', border: '#f59e0b30' };
      // P/LP combined: contains both pathogenic and likely (e.g. "Pathogenic/Likely pathogenic")
      if (s.includes('pathogenic') && s.includes('likely'))
        return { bg: '#f9731618', fg: '#f97316', border: '#f9731630' };
      // P only: red
      if (s.includes('pathogenic'))
        return { bg: '#ef444418', fg: '#ef4444', border: '#ef444430' };
      if (s.includes('risk') || s.includes('association') || s.includes('protective'))
        return { bg: '#3b82f618', fg: '#3b82f6', border: '#3b82f630' };
      return { bg: '#8b5cf618', fg: '#8b5cf6', border: '#8b5cf630' };
    }

    function VirtualVariantTable({ rows }) {
      const [compact, setCompact] = React.useState(() => window.innerWidth <= 768);
      React.useEffect(() => {
        const onResize = () => setCompact(window.innerWidth <= 768);
        window.addEventListener('resize', onResize);
        return () => window.removeEventListener('resize', onResize);
      }, []);
      const ROW_H = compact ? 132 : 44;
      const OVERSCAN = 8;
      const containerRef = React.useRef(null);
      const [scrollTop, setScrollTop] = React.useState(0);

      React.useEffect(() => {
        setScrollTop(0);
        if (containerRef.current) containerRef.current.scrollTop = 0;
      }, [rows]);

      const totalH = rows.length * ROW_H;
      const containerH = Math.min(totalH, ROW_H * (compact ? 5 : 15));
      const startIdx = Math.max(0, Math.floor(scrollTop / ROW_H) - OVERSCAN);
      const endIdx = Math.min(rows.length, Math.ceil((scrollTop + containerH) / ROW_H) + OVERSCAN);
      const visibleRows = rows.slice(startIdx, endIdx);
      const COLS = '130px 160px 150px 110px 190px 1fr 100px';

      return (
        <div style={{ display: 'flex', flexDirection: 'column' }}>
          {!compact && <div style={{
            display: 'grid', gridTemplateColumns: COLS, padding: '10px 14px',
            borderBottom: '1px solid var(--border)',
            fontSize: 11, fontWeight: 600, color: 'var(--text4)',
            textTransform: 'uppercase', letterSpacing: '0.04em', background: 'var(--surface)',
          }}>
            <span>Variant</span><span>Gene</span><span>Location</span>
            <span>Genotype</span><span>Significance</span><span>Condition</span><span>Quality</span>
          </div>}
          <div
            ref={containerRef}
            onScroll={e => setScrollTop(e.currentTarget.scrollTop)}
            style={{ overflowY: 'auto', height: containerH }}
          >
            <div style={{ height: startIdx * ROW_H }} />
            {visibleRows.map((v, i) => {
              const sc = sigBadgeStyle(v.clinvarSignificance);
              return (
                <div key={v.rsid || (startIdx + i)} style={{
                  display: 'grid',
                  gridTemplateColumns: compact ? 'minmax(0, 1fr) auto' : COLS,
                  gridTemplateAreas: compact ? '"variant significance" "gene genotype" "condition condition" "location quality"' : 'none',
                  rowGap: compact ? 7 : 0,
                  columnGap: compact ? 12 : 0,
                  padding: compact ? '13px 14px' : '0 14px', height: ROW_H, alignItems: 'center',
                  borderBottom: '1px solid #141414',
                }}>
                  <span className="mono-text" style={{ gridArea: compact ? 'variant' : 'auto', color: '#e5e5e5', fontSize: 12, fontWeight: 600 }}>{v.rsid || '-'}</span>
                  <span style={{ gridArea: compact ? 'gene' : 'auto', color: '#3b82f6', fontWeight: 600, fontSize: 12, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{v.gene || '-'}</span>
                  <span className="mono-text" style={{ gridArea: compact ? 'location' : 'auto', fontSize: 11 }}>chr{v.chrom}:{v.pos != null ? Number(v.pos).toLocaleString() : ''}</span>
                  <span className="genotype-badge" style={{ gridArea: compact ? 'genotype' : 'auto', justifySelf: compact ? 'end' : 'auto' }}>{v.ref}{' → '}{v.alt}{v.zygosity ? <span style={{ color: '#888', fontSize: 10 }}> · {v.zygosity}</span> : null}</span>
                  <span className="badge" style={{ gridArea: compact ? 'significance' : 'auto', justifySelf: compact ? 'end' : 'auto', background: sc.bg, color: sc.fg, borderColor: sc.border, fontSize: 10, maxWidth: compact ? 190 : '100%', overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{humanizeLabel(v.clinvarSignificance)}</span>
                  <span style={{ gridArea: compact ? 'condition' : 'auto', color: '#aaa', fontSize: 12, overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' }}>{conciseEvidenceLabel(v.conditionShort)}</span>
                  <span style={{ gridArea: compact ? 'quality' : 'auto', justifySelf: compact ? 'end' : 'auto', color: '#777', fontSize: 11 }}>{v.evidenceQuality || ''}</span>
                </div>
              );
            })}
            <div style={{ height: Math.max(0, (rows.length - endIdx) * ROW_H) }} />
          </div>
          {rows.length > 0 && (
            <div style={{ padding: '9px 14px', borderTop: '1px solid var(--border)', fontSize: 11, color: 'var(--text3)', display: 'flex', justifyContent: 'space-between', gap: 12, flexWrap: 'wrap' }}>
              <span>{rows.length.toLocaleString()} variants</span>
              <span>Scroll to explore · rendering {Math.min(endIdx - startIdx, rows.length)} rows</span>
            </div>
          )}
        </div>
      );
    }

    function VariantsView() {
      const hasPlp = VARIANTS_DATA && VARIANTS_DATA.length > 0;
      const hasAll = VARIANTS_ALL_DATA && VARIANTS_ALL_DATA.length > 0;
      if (!hasPlp && !hasAll) return <EmptyPanel title="Variants" panel="variants" />;

      const [search, setSearch] = React.useState('');
      const [sigFilter, setSigFilter] = React.useState('all');

      function matchesSearch(v) {
        if (!search) return true;
        const s = search.toLowerCase();
        return (v.rsid || '').toLowerCase().includes(s)
          || (v.gene || '').toLowerCase().includes(s)
          || (v.conditionShort || '').toLowerCase().includes(s)
          || (v.clinvarSignificance || '').toLowerCase().includes(s);
      }

      function matchesSigFilter(v) {
        if (sigFilter === 'all') return true;
        const s = (v.clinvarSignificance || '').toLowerCase();
        if (sigFilter === 'plp') return s.includes('pathogenic');
        if (sigFilter === 'vus') return s.includes('uncertain');
        if (sigFilter === 'benign') return s.includes('benign');
        if (sigFilter === 'other') return !s.includes('pathogenic') && !s.includes('uncertain') && !s.includes('benign');
        return true;
      }

      const plpFiltered = React.useMemo(
        () => hasPlp ? VARIANTS_DATA.filter(matchesSearch) : [],
        [search]
      );
      const allFiltered = React.useMemo(
        () => hasAll ? VARIANTS_ALL_DATA.filter(v => matchesSearch(v) && matchesSigFilter(v)) : [],
        [search, sigFilter]
      );

      const totalCount = hasAll ? VARIANTS_ALL_DATA.length : (hasPlp ? VARIANTS_DATA.length : 0);
      const plpCount = hasPlp ? VARIANTS_DATA.length : 0;

      const SIG_TABS = [
        ['all', 'All'],
        ['plp', 'Pathogenic labels'],
        ['vus', 'Uncertain'],
        ['benign', 'Benign'],
        ['other', 'Other'],
      ];

      return (
        <div className="view-content">
          <div className="view-header">
            <div>
              <h2 className="view-title">Variant Explorer</h2>
              <p className="view-subtitle">Exact allele matches against ClinVar records</p>
            </div>
            <div style={{ display: 'flex', gap: 8, alignItems: 'center' }}>
              {plpCount > 0 && (
                <span className="badge" style={{ background: '#f9731618', color: '#f97316', borderColor: '#f9731630' }}>
                  {plpCount} pathogenic-label matches
                </span>
              )}
              {totalCount > 0 && (
                <span className="badge" style={{ background: '#1a1a1a', color: '#666', borderColor: '#282828' }}>
                  {totalCount.toLocaleString()} total
                </span>
              )}
            </div>
          </div>

          <div className="card" style={{ padding: '14px 18px', marginBottom: 16, color: '#aaa', fontSize: 12, lineHeight: 1.6 }}>
            <strong style={{ color: '#e5e5e5' }}>Start here:</strong> use these database matches as review candidates. Each ClinVar label describes a specific variant–condition assertion. Inheritance, zygosity, symptoms, family history, and clinical confirmation establish personal relevance.
          </div>

          <input placeholder="Search rsID, gene, condition, or significance…"
            value={search} onChange={e => setSearch(e.target.value)}
            style={{ width: '100%', padding: '8px 14px', borderRadius: 8, background: 'var(--surface)', border: '1px solid var(--border)', color: 'var(--text)', fontFamily: 'var(--sans)', fontSize: 13, outline: 'none', marginBottom: 20 }} />

          {hasPlp && (
            <div style={{ marginBottom: 28 }}>
              <div style={{ fontSize: 11, fontWeight: 700, color: '#f97316', textTransform: 'uppercase', letterSpacing: '0.08em', marginBottom: 10, display: 'flex', alignItems: 'center', gap: 8 }}>
                <span style={{ width: 6, height: 6, borderRadius: '50%', background: '#f97316', display: 'inline-block' }} />
                Pathogenic / likely pathogenic labels to review
              </div>
              <div className="card" style={{ overflow: 'hidden' }}>
                {plpFiltered.length > 0
                  ? <VirtualVariantTable rows={plpFiltered} />
                  : <div style={{ padding: 24, textAlign: 'center', color: '#666' }}>Adjust your search to view pathogenic-label matches.</div>
                }
              </div>
            </div>
          )}

          {hasAll && (
            <div>
              <div className="variant-filter-row" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center', marginBottom: 10, gap: 10 }}>
                <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text4)', textTransform: 'uppercase', letterSpacing: '0.08em' }}>
                  Full ClinVar match inventory
                </div>
                <div className="variant-filter-tabs" style={{ display: 'flex', gap: 4 }}>
                  {SIG_TABS.map(([key, label]) => (
                    <button key={key} onClick={() => setSigFilter(key)} style={{
                      padding: '3px 10px', borderRadius: 6, fontSize: 11, fontWeight: 600,
                      cursor: 'pointer', border: '1px solid',
                      background: sigFilter === key ? 'var(--surface2)' : 'transparent',
                      color: sigFilter === key ? 'var(--text)' : 'var(--text4)',
                      borderColor: sigFilter === key ? 'var(--border2)' : 'transparent',
                    }}>{label}</button>
                  ))}
                </div>
              </div>
              <div className="card" style={{ overflow: 'hidden' }}>
                {allFiltered.length > 0
                  ? <VirtualVariantTable rows={allFiltered} />
                  : <div style={{ padding: 40, textAlign: 'center', color: '#666' }}>Adjust the search or filter to view matching variants.</div>
                }
              </div>
            </div>
          )}
        </div>
      );
    }

    function PharmacogenomicsView() {
      if (!PGX_DATA) return <EmptyPanel title="Medication Response" panel="pgx" />;
      const impactColors = PGX_IMPACT_COLORS;
      // Order by finding severity so actionable results sort to the top:
      // high-impact (poor/elevated) first, then reduced/increased/moderate,
      // then normal, then ungraded/no-call markers last.
      const PGX_SORT_RANK = { poor: 0, elevated: 0, reduced: 1, increased: 1, moderate: 1, normal: 2 };
      const pgxRank = d => PGX_SORT_RANK[d.impact] ?? 3;
      const sortedPgx = PGX_DATA.slice().sort((a, b) => pgxRank(a) - pgxRank(b));
      return (
        <div className="view-content">
          <div className="view-header">
            <div>
              <h2 className="view-title">Medication Response</h2>
              <p className="view-subtitle">How genetic evidence may affect specific medications</p>
            </div>
          </div>
          <div className="card" style={{ padding: '14px 18px', marginBottom: 20, color: '#aaa', fontSize: 12, lineHeight: 1.6 }}>
            <strong style={{ color: '#e5e5e5' }}>Use this with a clinician or pharmacist.</strong> Pharmacogenomic results support medication review, while treatment changes stay guided by a qualified clinician or pharmacist.
          </div>
          <div className="pgx-grid">
            {sortedPgx.map((d, i) => {
              const ic = impactColors[d.impact] || '#666';
              const primaryDrug = Array.isArray(d.drugs) && d.drugs[0] ? (typeof d.drugs[0] === 'string' ? d.drugs[0] : d.drugs[0].name) : null;
              const variantContext = d.rsid || d.variant_or_haplotype || d.diplotype || d.phenotype || '';
              return (
                <div key={pgxRowKey(d, i)} className="pgx-card">
                  <div style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start' }}>
                    <div>
                      <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                        <span style={{ color: '#f5f5f5', fontWeight: 700, fontSize: 15 }}>{primaryDrug || d.gene || 'PGx row'}</span>
                        {d.gene && <span style={{ color: '#3b82f6', fontSize: 12, fontFamily: 'var(--mono)' }}>{d.gene}</span>}
                      </div>
                      <div style={{ color: ic, fontSize: 13, fontWeight: 600, marginTop: 4 }}>{variantContext}</div>
                    </div>
                    {(d.readiness || d.impact) && <span className="badge" style={{ background: ic + '18', color: ic, borderColor: ic + '30' }}>{reviewTypeLabel(d.readiness || d.impact)}</span>}
                  </div>
                  {d.recommendation_text && (
                    <div style={{ marginTop: 10, color: '#aaa', fontSize: 12, lineHeight: 1.55 }}>{d.recommendation_text}</div>
                  )}
                  {Array.isArray(d.drugs) && d.drugs.length > 0 && (
                    <div style={{ display: 'flex', flexWrap: 'wrap', gap: 4, marginTop: 10 }}>
                      {d.drugs.map((drug, j) => {
                        const name = typeof drug === 'string' ? drug : drug.name;
                        const rec = typeof drug === 'string' ? null : drug.recommendation;
                        return (
                          <span key={j} className="drug-chip" title={rec || ''}>{name}</span>
                        );
                      })}
                    </div>
                  )}
                  <div style={{ marginTop: 8, display: 'flex', gap: 8, flexWrap: 'wrap', color: '#555', fontSize: 11 }}>
                    {d.sample_relevance_state && <span>{reviewTypeLabel(d.sample_relevance_state)}</span>}
                    {d.row_type && <span>{reviewTypeLabel(d.row_type)}</span>}
                  </div>
                </div>
              );
            })}
          </div>
        </div>
      );
    }

    function RiskScoresView() {
      if (!PRS_DATA) return <EmptyPanel title="Risk Review" panel="risk" />;
      const prsRows = PRS_DATA.filter(isPrsRow);
      const reviewRows = PRS_DATA.filter(row => !isPrsRow(row));
      return (
        <div className="view-content">
          <div className="view-header">
            <div>
              <h2 className="view-title">Risk & Condition Review</h2>
              <p className="view-subtitle">Separate review candidates from calibrated risk estimates</p>
            </div>
          </div>
          <div className="card" style={{ padding: '14px 18px', marginBottom: 20, color: '#aaa', fontSize: 12, lineHeight: 1.6 }}>
            <strong style={{ color: '#e5e5e5' }}>Interpretation standard:</strong> calibrate each raw polygenic score to a reference population before assigning a percentile or relative-risk interpretation. Complete variant review with inheritance, genotype, phenotype, and clinical confirmation.
          </div>
          {reviewRows.length > 0 && (
            <div style={{ marginBottom: 28 }}>
              <div style={{ fontSize: 11, fontWeight: 700, color: '#3b82f6', textTransform: 'uppercase', letterSpacing: '0.08em', marginBottom: 10 }}>
                Variant and condition review targets
              </div>
              <div className="risk-grid">
                {reviewRows.map((d, i) => {
                  const sig = firstCountLabel(d.clinical_significance_counts);
                  const zygosity = firstCountLabel(d.zygosity_counts);
                  const combinedLabel = riskReviewLabel(d);
                  const labelParts = combinedLabel.split(' / ');
                  const geneLabel = d.gene || (labelParts.length > 1 ? labelParts.shift() : null);
                  const conditionLabel = conciseEvidenceLabel(d.condition || (labelParts.length > 0 ? labelParts.join(' / ') : combinedLabel));
                  return (
                    <div key={d.group_id || d.candidate_id || d.trait || i} className="risk-card">
                      <div className="risk-card-title-row" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8 }}>
                        <div style={{ minWidth: 0 }}>
                          {geneLabel && <div className="mono-text" style={{ color: '#3b82f6', fontSize: 11, fontWeight: 600, marginBottom: 5 }}>{geneLabel}</div>}
                          <div style={{ color: '#e5e5e5', fontWeight: 600, fontSize: 14, lineHeight: 1.4 }}>{conditionLabel || '-'}</div>
                        </div>
                        <span className="badge" style={{ background: '#3b82f618', color: '#3b82f6', borderColor: '#3b82f630' }}>{reviewTypeLabel(d.group_type || d.row_type)}</span>
                      </div>
                      <div style={{ marginTop: 10, display: 'flex', gap: 8, flexWrap: 'wrap' }}>
                        {sig && <span className="badge" style={{ background: '#1a1a1a', color: '#aaa', borderColor: '#282828' }}>{sig.replace(/_/g, ' ')}</span>}
                        {zygosity && <span className="badge" style={{ background: '#1a1a1a', color: '#aaa', borderColor: '#282828' }}>{zygosity.replace(/_/g, ' ')}</span>}
                        {Array.isArray(d.missing_interpretation_gates) && d.missing_interpretation_gates.map(gate => (
                          <span key={gate} className="badge" style={{ background: '#f59e0b18', color: '#f59e0b', borderColor: '#f59e0b30' }}>{reviewTypeLabel(gate)}</span>
                        ))}
                      </div>
                      <div style={{ marginTop: 8, display: 'flex', gap: 12, flexWrap: 'wrap', color: '#666', fontSize: 11 }}>
                        <span>Review candidate · clinical confirmation required</span>
                        {Array.isArray(d.candidate_ids) && d.candidate_ids.length > 0 && <span>{d.candidate_ids.length} linked variants</span>}
                      </div>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
          {prsRows.length > 0 && (
            <div>
              <div style={{ fontSize: 11, fontWeight: 700, color: 'var(--text4)', textTransform: 'uppercase', letterSpacing: '0.08em', marginBottom: 10 }}>
                Polygenic score calculations
              </div>
              <div className="risk-grid">
                {prsRows.map((d, i) => {
                  const level = prsLevel(d.percentile);
                  const scoreNum = d.score != null ? Number(d.score) : null;
                  const scoreStr = scoreNum != null ? (scoreNum > 0 ? '+' : '') + scoreNum.toFixed(3) : '-';
                  return (
                    <div key={d.score_id || d.trait || i} className="risk-card">
                      <div className="risk-card-title-row" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 8 }}>
                        <div style={{ color: '#e5e5e5', fontWeight: 600, fontSize: 14 }}>{d.trait}</div>
                        {Array.isArray(d.sources) && d.sources.length > 0 && (
                          <span className="mono-text" style={{ color: '#555', fontSize: 10, whiteSpace: 'nowrap' }}>{d.sources[0]}</span>
                        )}
                      </div>
                      <div style={{ marginTop: 10 }}>
                        {d.percentile != null ? (
                          <div style={{ display: 'flex', alignItems: 'baseline', gap: 10 }}>
                            <span style={{ fontSize: 20, fontWeight: 700, color: level.color }}>{level.label}</span>
                            <span className="badge" style={{ background: level.color + '18', color: level.color, borderColor: level.color + '30' }}>{d.percentile}th percentile</span>
                          </div>
                        ) : (
                          <div>
                            <div style={{ color: '#e5e5e5', fontSize: 14, fontWeight: 600 }}>Score calculated</div>
                            <div style={{ color: '#777', fontSize: 11, marginTop: 3 }}>Calibration will add a percentile and absolute-risk interpretation.</div>
                          </div>
                        )}
                      </div>
                      {d.note && d.percentile != null && (
                        <div style={{ marginTop: 10, color: '#999', fontSize: 12, lineHeight: 1.6 }}>{d.note}</div>
                      )}
                      <div style={{ marginTop: 8, display: 'flex', gap: 12, flexWrap: 'wrap' }}>
                        {d.overlap != null && <span style={{ color: '#555', fontSize: 11 }}>overlap: {d.overlap}</span>}
                        {d.ancestryAdjusted != null && <span style={{ color: '#555', fontSize: 11 }}>{d.ancestryAdjusted ? 'population adjustment applied' : 'population adjustment pending'}</span>}
                      </div>
                      <details style={{ marginTop: 10, color: '#555', fontSize: 11 }}>
                        <summary style={{ cursor: 'pointer' }}>Technical score details</summary>
                        <div className="mono-text" style={{ marginTop: 6 }}>Raw weighted score: {scoreStr}</div>
                      </details>
                    </div>
                  );
                })}
              </div>
            </div>
          )}
        </div>
      );
    }

    function AncestryView() {
      if (!ANCESTRY_DATA) return <EmptyPanel title="Ancestry" panel="ancestry" />;
      const d = ANCESTRY_DATA;
      const superpopulationCentroids = Array.isArray(d.superpopulationCentroids) ? d.superpopulationCentroids : [];
      const populationCentroids = Array.isArray(d.populationCentroids) ? d.populationCentroids : [];
      const closestSuperpopulation = d.closestSuperpopulation || {};
      const closestPopulation = d.closestPopulation || {};
      const distanceNote = 'PCA centroid distance · lower values indicate closer reference similarity';

      const centroidRows = (rows, broad) => (
        <div style={{ display: 'flex', flexDirection: 'column', gap: 10 }}>
          {rows.map((row, i) => {
            const sp = broad ? row.label : (POP_SUPERPOP[row.label] || 'OTH');
            return (
              <div key={`${row.label}-${i}`} style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'center' }}>
                <div style={{ display: 'flex', alignItems: 'center', gap: 8 }}>
                  <span style={{ width: 4, height: 4, borderRadius: '50%', background: SUPERPOP_COLORS[sp] || '#888', display: 'inline-block', flexShrink: 0 }} />
                  <div>
                    <span style={{ color: '#e5e5e5', fontSize: 12, fontWeight: 500 }}>{POP_LABELS[row.label] || row.label}</span>
                    <span className="mono-text" style={{ color: '#555', fontSize: 10, marginLeft: 6 }}>{row.label}</span>
                  </div>
                </div>
                <span className="mono-text" style={{ fontSize: 11 }}>{Number(row.distance).toFixed(4)}</span>
              </div>
            );
          })}
          <span style={{ color: '#555', fontSize: 10 }}>{distanceNote}</span>
        </div>
      );

      const rankedReferenceGroups = (rows, broad, maxRows) => {
        const plotted = rows.slice(0, maxRows || rows.length);
        return (
          <div style={{ display: 'flex', flexDirection: 'column', gap: 8 }}>
              {plotted.map((row, i) => {
                const sp = broad ? row.label : (POP_SUPERPOP[row.label] || 'OTH');
                const color = SUPERPOP_COLORS[sp] || '#888';
                return (
                  <div key={`${row.label}-${i}`} style={{ display: 'grid', gridTemplateColumns: '32px minmax(0, 1fr)', alignItems: 'center', gap: 10, padding: '9px 10px', borderRadius: 8, background: i === 0 ? color + '12' : '#141414' }}>
                    <div className="mono-text" style={{ width: 28, height: 28, borderRadius: '50%', display: 'flex', alignItems: 'center', justifyContent: 'center', background: i === 0 ? color : '#222', color: i === 0 ? '#0a0a0a' : '#888', fontWeight: 700 }}>{i + 1}</div>
                    <div style={{ minWidth: 0 }}>
                      <div style={{ color: i === 0 ? '#f5f5f5' : '#ccc', fontSize: 13, fontWeight: i === 0 ? 700 : 500, whiteSpace: 'nowrap', overflow: 'hidden', textOverflow: 'ellipsis' }}>{POP_LABELS[row.label] || row.label}</div>
                      <div style={{ color: '#666', fontSize: 10, marginTop: 2 }}><span className="mono-text">{row.label}</span>{i === 0 ? ' · closest match in this comparison' : ''}</div>
                    </div>
                  </div>
                );
              })}
            {plotted.length < rows.length && (
              <div style={{ color: '#666', fontSize: 11, marginTop: 4 }}>Showing the {plotted.length} closest groups. The complete technical ranking is available below.</div>
            )}
          </div>
        );
      };

      return (
        <div className="view-content">
          <div className="view-header">
            <div>
              <h2 className="view-title">Ancestry Context</h2>
              <p className="view-subtitle">How your DNA pattern compares with people in the 1000 Genomes reference dataset</p>
            </div>
            {d.overlapFraction != null && (
              <span className="badge" style={{ background: '#3b82f618', color: '#3b82f6', borderColor: '#3b82f630' }}>
                {Math.round(d.overlapFraction * 100)}% ancestry markers usable
              </span>
            )}
          </div>

          <div className="card" style={{ padding: '22px 24px', marginBottom: 20 }}>
            <div style={{ fontSize: 11, color: 'var(--text4)', textTransform: 'uppercase', letterSpacing: '0.06em', marginBottom: 8 }}>Your closest reference match</div>
            <div style={{ fontSize: 30, fontWeight: 800, color: SUPERPOP_COLORS[closestSuperpopulation.label] || '#e5e5e5' }}>{POP_LABELS[closestSuperpopulation.label] || closestSuperpopulation.label || 'Reference match pending'}</div>
            <div style={{ color: '#bbb', fontSize: 14, marginTop: 8, lineHeight: 1.6 }}>
              Your DNA pattern most closely matches the <strong>{POP_LABELS[closestSuperpopulation.label] || closestSuperpopulation.label || 'nearest'}</strong> samples in this reference dataset. The closest specifically named group is <strong>{POP_LABELS[closestPopulation.label] || closestPopulation.label || 'pending'}</strong>.
            </div>
            <div style={{ color: '#777', fontSize: 11, marginTop: 10 }}>Use this as a reference-dataset similarity result. Ancestry percentages, ethnicity, and identity each require different evidence.</div>
          </div>

          <div className="two-col">
            <div className="card">
              <div className="card-header"><span>Closest named comparison groups</span></div>
              <div className="card-body">
                {rankedReferenceGroups(populationCentroids, false, 5)}
              </div>
            </div>
            <div className="card">
              <div className="card-header"><span>How to understand the result</span></div>
              <div className="card-body" style={{ color: '#aaa', fontSize: 12, lineHeight: 1.7 }}>
                <div style={{ marginBottom: 10 }}><strong style={{ color: '#e5e5e5' }}>What it says:</strong> among the people included in this public dataset, your overall DNA pattern is closest to the groups shown here.</div>
                <div style={{ marginBottom: 10 }}><strong style={{ color: '#e5e5e5' }}>Scope:</strong> this result compares your overall pattern with reference groups. Ancestry composition and personal identity use additional evidence and methods.</div>
                <div><strong style={{ color: '#e5e5e5' }}>Data quality:</strong> {d.markerOverlapQuality || 'pending'} marker overlap{d.overlapFraction != null ? ` (${Math.round(d.overlapFraction * 100)}% of panel markers usable)` : ''}.</div>
              </div>
            </div>
          </div>
          <div style={{ display: 'flex', flexDirection: 'column', gap: 16 }}>
            <details className="card">
              <summary className="card-header" style={{ cursor: 'pointer' }}>Technical PCA distances and full ranking</summary>
              <div className="card-body two-col">
                <div>
                  <div style={{ color: '#aaa', fontSize: 11, marginBottom: 12 }}>Population-label centroids</div>
                  {centroidRows(populationCentroids, false)}
                </div>
                <div>
                  <div style={{ color: '#aaa', fontSize: 11, marginBottom: 12 }}>Broad reference clusters</div>
                  {centroidRows(superpopulationCentroids, true)}
                </div>
              </div>
            </details>
          </div>
        </div>
      );
    }

    // One entry per screened condition, in screen order, with the marker rows
    // read for it. `finding` says what the genome shows across those markers.
    function healthMarkerConditions(rows) {
      const conditions = [];
      const byId = {};
      rows.forEach(row => {
        const id = row.domainId || row.condition || row.rsid;
        if (!byId[id]) {
          byId[id] = {
            id,
            condition: row.condition || row.gene || row.rsid,
            haplotype: row.haplotype || null,
            measurements: Array.isArray(row.measurements) ? row.measurements : [],
            markers: [],
          };
          conditions.push(byId[id]);
        }
        byId[id].markers.push(row);
      });
      conditions.forEach(c => {
        const read = c.markers.filter(m => m.callState === 'genotype_observed');
        c.found = read.filter(m => Number(m.effectAlleleCopies) > 0);
        if (c.found.length > 0) c.finding = 'found';
        else if (read.length === c.markers.length) c.finding = 'not_found';
        else if (read.length > 0) c.finding = 'partly_read';
        else c.finding = 'not_read';
      });
      const order = { found: 0, partly_read: 1, not_read: 2, not_found: 3 };
      return conditions.slice().sort((a, b) => order[a.finding] - order[b.finding]);
    }

    function HealthMarkersView() {
      if (!HEALTH_DATA) return <EmptyPanel title="Health Markers" panel="health_markers" />;
      const conditions = healthMarkerConditions(HEALTH_DATA);
      const readCount = HEALTH_DATA.filter(m => m.callState === 'genotype_observed').length;
      const foundCount = conditions.filter(c => c.finding === 'found').length;
      const findings = {
        found: { label: 'Effect allele found', color: '#f59e0b' },
        not_found: { label: 'Effect allele not found', color: '#10b981' },
        partly_read: { label: 'Partly read', color: '#888888' },
        not_read: { label: 'Not read from this file', color: '#888888' },
      };
      const unreadLabels = {
        no_call: 'No call in this file',
        not_covered: 'Not in this file',
        low_quality_genotype: 'Low-quality call',
        unexpected_alleles: 'Unexpected alleles',
      };
      return (
        <div className="view-content">
          <div className="view-header">
            <div>
              <h2 className="view-title">Health Markers</h2>
              <p className="view-subtitle">Well-established single markers read from your genome</p>
            </div>
          </div>
          <div className="stats-grid health-stats">
            <div className="stat-card"><div className="stat-value" style={{ color: '#f59e0b' }}>{foundCount}</div><div className="stat-label">Conditions with an effect allele</div><div className="stat-sub">of {conditions.length} screened</div></div>
            <div className="stat-card"><div className="stat-value" style={{ color: '#3b82f6' }}>{readCount}</div><div className="stat-label">Markers read</div><div className="stat-sub">of {HEALTH_DATA.length} in the screen</div></div>
            <div className="stat-card"><div className="stat-value" style={{ color: '#888' }}>{HEALTH_DATA.length - readCount}</div><div className="stat-label">Markers not read</div><div className="stat-sub">unknown, not absent</div></div>
          </div>
          <div className="card" style={{ padding: '14px 18px', marginBottom: 20, color: '#aaa', fontSize: 12, lineHeight: 1.6 }}>
            <strong style={{ color: '#e5e5e5' }}>A first-pass screen, one marker at a time.</strong> Each result is one factor among many and is not a diagnosis or an overall risk estimate. Rare variants, medication response and polygenic scores have their own sections. Confirm any result that matters to a health decision with clinical testing.
          </div>
          <div className="health-grid">
            {conditions.map(c => {
              const f = findings[c.finding];
              return (
                <div key={c.id} className="health-card">
                  <div className="health-card-title-row" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 10 }}>
                    <div>
                      <div style={{ color: '#e5e5e5', fontWeight: 600, fontSize: 14 }}>{c.condition}</div>
                      {c.haplotype && <div style={{ color: '#aaa', fontSize: 12, marginTop: 4 }}>Combined genotype <span className="genotype-badge">{c.haplotype}</span></div>}
                    </div>
                    <span className="badge" style={{ background: f.color + '18', color: f.color, borderColor: f.color + '30', textTransform: 'none' }}>{f.label}</span>
                  </div>
                  <div style={{ display: 'flex', flexDirection: 'column', gap: 8, marginTop: 12 }}>
                    {c.markers.map(m => {
                      const read = m.callState === 'genotype_observed';
                      const copies = Number(m.effectAlleleCopies) || 0;
                      return (
                        <div key={m.rsid} className="health-marker-row">
                          <div>
                            <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap' }}>
                              <span className="mono-text" style={{ color: '#3b82f6' }}>{m.gene}</span>
                              <span className="mono-text">{m.rsid}</span>
                            </div>
                            {m.alleleName && <div style={{ color: '#888', fontSize: 11, marginTop: 3 }}>{m.alleleName}</div>}
                          </div>
                          <div style={{ display: 'flex', gap: 8, alignItems: 'center', flexWrap: 'wrap', justifyContent: 'flex-end' }}>
                            {read && m.genotype && <span className="genotype-badge">{m.genotype}</span>}
                            <span style={{ color: read && copies > 0 ? '#f59e0b' : '#888', fontSize: 11, whiteSpace: 'nowrap' }}>
                              {read
                                ? `${copies} ${copies === 1 ? 'copy' : 'copies'} of ${m.effectAllele}`
                                : (unreadLabels[m.callState] || 'Not read')}
                            </span>
                          </div>
                        </div>
                      );
                    })}
                  </div>
                  {c.found.map(m => (
                    <div key={m.rsid} style={{ marginTop: 14 }}>
                      <div style={{ color: '#666', fontSize: 10, textTransform: 'uppercase', letterSpacing: '0.05em' }}>What research reports · {m.gene} {m.rsid}</div>
                      <div style={{ color: '#999', fontSize: 12, lineHeight: 1.6, marginTop: 5 }}>{m.effect}</div>
                      {Array.isArray(m.caveats) && m.caveats.length > 0 && (
                        <ul className="health-caveats">
                          {m.caveats.map((caveat, i) => <li key={i}>{caveat}</li>)}
                        </ul>
                      )}
                      {Array.isArray(m.sources) && m.sources.length > 0 && (
                        <div style={{ color: '#555', fontSize: 10, lineHeight: 1.5, marginTop: 6 }}>
                          Sources: {m.sources.map(source => source.source).filter(Boolean).join('; ')}
                        </div>
                      )}
                    </div>
                  ))}
                  {c.finding === 'found' && c.measurements.length > 0 && (
                    <div style={{ marginTop: 14 }}>
                      <div style={{ color: '#666', fontSize: 10, textTransform: 'uppercase', letterSpacing: '0.05em' }}>Lab values that show whether it is active</div>
                      <div style={{ display: 'flex', gap: 6, flexWrap: 'wrap', marginTop: 6 }}>
                        {c.measurements.map(measurement => <span key={measurement.loinc || measurement.label} className="drug-chip">{measurement.label}</span>)}
                      </div>
                    </div>
                  )}
                </div>
              );
            })}
          </div>
        </div>
      );
    }

    function NutrigenomicsView() {
      if (!NUTRI_DATA) return <EmptyPanel title="Nutrigenomics" panel="nutrigenomics" />;
      const tierColors = { established: '#10b981', probable: '#f59e0b', emerging: '#8b5cf6' };
      return (
        <div className="view-content">
          <div className="view-header">
            <div>
              <h2 className="view-title">Nutrition Marker Reference</h2>
              <p className="view-subtitle">Research context for gene–nutrition markers</p>
            </div>
          </div>
          <div className="card" style={{ padding: '14px 18px', marginBottom: 20, color: '#aaa', fontSize: 12, lineHeight: 1.6 }}>
            <strong style={{ color: '#e5e5e5' }}>Use these records as nutrition research background.</strong> Personal interpretation begins with genotype evidence at each marker. A qualified clinician or dietitian can connect confirmed results with diet or supplement decisions.
          </div>
          <div className="nutri-grid">
            {NUTRI_DATA.map((d, i) => {
              const tc = tierColors[d.evidenceTier] || '#666';
              return (
                <div key={i} className="nutri-card">
                  <div className="nutri-card-title-row" style={{ display: 'flex', justifyContent: 'space-between', alignItems: 'flex-start', gap: 10 }}>
                    <div>
                      <div style={{ color: '#e5e5e5', fontWeight: 600, fontSize: 14 }}>{d.marker}</div>
                      <div style={{ display: 'flex', gap: 8, marginTop: 4, alignItems: 'center' }}>
                        <span className="mono-text" style={{ color: '#3b82f6' }}>{d.gene}</span>
                        <span className="mono-text">{d.rsid}</span>
                        {d.status && <span className="genotype-badge">{d.status}</span>}
                      </div>
                    </div>
                    <span className="badge" style={{ background: tc + '18', color: tc, borderColor: tc + '30' }}>{d.evidenceTier}</span>
                  </div>
                  <div style={{ color: '#666', fontSize: 10, textTransform: 'uppercase', letterSpacing: '0.05em', marginTop: 12 }}>What research reports</div>
                  <div style={{ color: '#999', fontSize: 12, lineHeight: 1.6, marginTop: 5 }}>{d.recommendation}</div>
                </div>
              );
            })}
          </div>
        </div>
      );
    }

    function Sidebar({ active, onNav }) {
      let lastSection = '';
      return (
        <div className="sidebar">
          <div className="sidebar-logo">
            <img className="sidebar-logo-icon" alt="Genomi" src="__GENOMI_LOGO_DATA_URL__" />
            <span className="sidebar-logo-text">Genomi</span>
            <span className="sidebar-logo-version">v0.4</span>
          </div>
          <nav className="sidebar-nav">
            {AVAILABLE_NAV.map(item => {
              const showSection = item.section !== lastSection;
              lastSection = item.section;
              return (
                <React.Fragment key={item.id}>
                  {showSection && <div className="sidebar-section-label">{item.section}</div>}
                  <div className={`nav-item ${active === item.id ? 'active' : ''}`} onClick={() => onNav(item.id)}>
                    <span className="nav-icon">{item.icon}</span>
                    <span>{item.label}</span>
                  </div>
                </React.Fragment>
              );
            })}
          </nav>
          <div className="sidebar-footer">
            Experimental · Research use only<br />
            Clinical confirmation supports health decisions
            {RENDERED_AT && <span className="timestamp">rendered {RENDERED_AT}</span>}
          </div>
        </div>
      );
    }

    function MobileNav({ active, onNav }) {
      return (
        <nav className="mobile-nav" aria-label="Dashboard pages">
          {AVAILABLE_NAV.map(item => (
            <button
              key={item.id}
              className={`mobile-nav-item ${active === item.id ? 'active' : ''}`}
              onClick={() => onNav(item.id)}
            >
              {item.label}
            </button>
          ))}
        </nav>
      );
    }

    function App() {
      const [view, setView] = React.useState((AVAILABLE_NAV[0] && AVAILABLE_NAV[0].id) || 'overview');
      const [tweaks, setTweaks] = React.useState(TWEAK_DEFAULTS);
      const mainRef = React.useRef(null);
      const accent = ACCENT_MAP[tweaks.accentColor] || ACCENT_MAP.green;
      React.useEffect(() => {
        document.documentElement.style.setProperty('--green', accent.primary);
      }, [accent.primary]);
      const navigate = nextView => {
        setView(nextView);
        window.requestAnimationFrame(() => {
          if (mainRef.current) mainRef.current.scrollTo({ top: 0, behavior: 'auto' });
        });
      };
      const viewLabel = NAV_ITEMS.find(n => n.id === view)?.label || 'Overview';
      const renderView = () => {
        switch (view) {
          case 'overview': return <OverviewView onNav={navigate} />;
          case 'variants': return <VariantsView />;
          case 'pharmacogenomics': return <PharmacogenomicsView />;
          case 'health': return <HealthMarkersView />;
          case 'risk': return <RiskScoresView />;
          case 'ancestry': return <AncestryView />;
          case 'nutrigenomics': return <NutrigenomicsView />;
          default: return <OverviewView onNav={navigate} />;
        }
      };
      const setTweak = (k, v) => setTweaks(prev => ({ ...prev, [k]: v }));
      return (
        <React.Fragment>
          <Sidebar active={view} onNav={navigate} />
          <div className="main" ref={mainRef}>
            <div className="topbar">
              <span className="topbar-title">{viewLabel}</span>
              <div className="topbar-right">
                <div className="topbar-status">
                  <span style={{ color: accent.primary }}>●</span>
                  <span className="sample-id">{GENOME_SUMMARY?.sampleId || 'Select an active genome'}</span>
                  {GENOME_SUMMARY?.genomeBuild && <><span style={{ color: '#333' }}>·</span><span>{GENOME_SUMMARY.genomeBuild}</span></>}
                </div>
              </div>
            </div>
            <MobileNav active={view} onNav={navigate} />
            {renderView()}
          </div>
          <div className="tweaks-panel" style={{ position: 'fixed', right: 16, bottom: 16, zIndex: 100 }}>
            <details style={{ background: 'var(--surface)', border: '1px solid var(--border)', borderRadius: 10, padding: '6px 10px', color: 'var(--text3)', fontSize: 11 }}>
              <summary style={{ cursor: 'pointer' }}>Genomi Tweaks</summary>
              <div style={{ marginTop: 8, display: 'flex', flexDirection: 'column', gap: 6 }}>
                <label style={{ display: 'flex', justifyContent: 'space-between', gap: 8 }}>
                  Accent
                  <select value={tweaks.accentColor} onChange={e => setTweak('accentColor', e.target.value)}>
                    <option value="green">green</option>
                    <option value="blue">blue</option>
                    <option value="purple">purple</option>
                    <option value="amber">amber</option>
                  </select>
                </label>
                <label style={{ display: 'flex', justifyContent: 'space-between', gap: 8 }}>
                  Show support
                  <input type="checkbox" checked={!!tweaks.showSupport} onChange={e => setTweak('showSupport', e.target.checked)} />
                </label>
                <label style={{ display: 'flex', justifyContent: 'space-between', gap: 8 }}>
                  Compact cards
                  <input type="checkbox" checked={!!tweaks.compactCards} onChange={e => setTweak('compactCards', e.target.checked)} />
                </label>
              </div>
            </details>
          </div>
        </React.Fragment>
      );
    }

    ReactDOM.createRoot(document.getElementById('root')).render(<App />);
