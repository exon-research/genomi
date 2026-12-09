// AUTO-GENERATED chunk 3/3 from dashboard sources by scripts/build_dashboard.py - do not edit by hand.
// source-sha256: ed08d89f160e5fba8d81d49e6e84e406d11ffce7a3f56d43ff7f1280028f798c
    className: "stat-sub"
  }, "of ", HEALTH_DATA.length, " in the screen")), /*#__PURE__*/React.createElement("div", {
    className: "stat-card"
  }, /*#__PURE__*/React.createElement("div", {
    className: "stat-value",
    style: {
      color: '#888'
    }
  }, HEALTH_DATA.length - readCount), /*#__PURE__*/React.createElement("div", {
    className: "stat-label"
  }, "Markers not read"), /*#__PURE__*/React.createElement("div", {
    className: "stat-sub"
  }, "unknown, not absent"))), /*#__PURE__*/React.createElement("div", {
    className: "card",
    style: {
      padding: '14px 18px',
      marginBottom: 20,
      color: '#aaa',
      fontSize: 12,
      lineHeight: 1.6
    }
  }, /*#__PURE__*/React.createElement("strong", {
    style: {
      color: '#e5e5e5'
    }
  }, "A first-pass screen, one marker at a time."), " Each result is one factor among many and is not a diagnosis or an overall risk estimate. Rare variants, medication response and polygenic scores have their own sections. Confirm any result that matters to a health decision with clinical testing."), /*#__PURE__*/React.createElement("div", {
    className: "health-grid"
  }, conditions.map(c => {
    const f = findings[c.finding];
    return /*#__PURE__*/React.createElement("div", {
      key: c.id,
      className: "health-card"
    }, /*#__PURE__*/React.createElement("div", {
      className: "health-card-title-row",
      style: {
        display: 'flex',
        justifyContent: 'space-between',
        alignItems: 'flex-start',
        gap: 10
      }
    }, /*#__PURE__*/React.createElement("div", null, /*#__PURE__*/React.createElement("div", {
      style: {
        color: '#e5e5e5',
        fontWeight: 600,
        fontSize: 14
      }
    }, c.condition), c.haplotype && /*#__PURE__*/React.createElement("div", {
      style: {
        color: '#aaa',
        fontSize: 12,
        marginTop: 4
      }
    }, "Combined genotype ", /*#__PURE__*/React.createElement("span", {
      className: "genotype-badge"
    }, c.haplotype))), /*#__PURE__*/React.createElement("span", {
      className: "badge",
      style: {
        background: f.color + '18',
        color: f.color,
        borderColor: f.color + '30',
        textTransform: 'none'
      }
    }, f.label)), /*#__PURE__*/React.createElement("div", {
      style: {
        display: 'flex',
        flexDirection: 'column',
        gap: 8,
        marginTop: 12
      }
    }, c.markers.map(m => {
      const read = m.callState === 'genotype_observed';
      const copies = Number(m.effectAlleleCopies) || 0;
      return /*#__PURE__*/React.createElement("div", {
        key: m.rsid,
        className: "health-marker-row"
      }, /*#__PURE__*/React.createElement("div", null, /*#__PURE__*/React.createElement("div", {
        style: {
          display: 'flex',
          gap: 8,
          alignItems: 'center',
          flexWrap: 'wrap'
        }
      }, /*#__PURE__*/React.createElement("span", {
        className: "mono-text",
        style: {
          color: '#3b82f6'
        }
      }, m.gene), /*#__PURE__*/React.createElement("span", {
        className: "mono-text"
      }, m.rsid)), m.alleleName && /*#__PURE__*/React.createElement("div", {
        style: {
          color: '#888',
          fontSize: 11,
          marginTop: 3
        }
      }, m.alleleName)), /*#__PURE__*/React.createElement("div", {
        style: {
          display: 'flex',
          gap: 8,
          alignItems: 'center',
          flexWrap: 'wrap',
          justifyContent: 'flex-end'
        }
      }, read && m.genotype && /*#__PURE__*/React.createElement("span", {
        className: "genotype-badge"
      }, m.genotype), /*#__PURE__*/React.createElement("span", {
        style: {
          color: read && copies > 0 ? '#f59e0b' : '#888',
          fontSize: 11,
          whiteSpace: 'nowrap'
        }
      }, read ? `${copies} ${copies === 1 ? 'copy' : 'copies'} of ${m.effectAllele}` : unreadLabels[m.callState] || 'Not read')));
    })), c.found.map(m => /*#__PURE__*/React.createElement("div", {
      key: m.rsid,
      style: {
        marginTop: 14
      }
    }, /*#__PURE__*/React.createElement("div", {
      style: {
        color: '#666',
        fontSize: 10,
        textTransform: 'uppercase',
        letterSpacing: '0.05em'
      }
    }, "What research reports \xB7 ", m.gene, " ", m.rsid), /*#__PURE__*/React.createElement("div", {
      style: {
        color: '#999',
        fontSize: 12,
        lineHeight: 1.6,
        marginTop: 5
      }
    }, m.effect), Array.isArray(m.caveats) && m.caveats.length > 0 && /*#__PURE__*/React.createElement("ul", {
      className: "health-caveats"
    }, m.caveats.map((caveat, i) => /*#__PURE__*/React.createElement("li", {
      key: i
    }, caveat))), Array.isArray(m.sources) && m.sources.length > 0 && /*#__PURE__*/React.createElement("div", {
      style: {
        color: '#555',
        fontSize: 10,
        lineHeight: 1.5,
        marginTop: 6
      }
    }, "Sources: ", m.sources.map(source => source.source).filter(Boolean).join('; ')))), c.finding === 'found' && c.measurements.length > 0 && /*#__PURE__*/React.createElement("div", {
      style: {
        marginTop: 14
      }
    }, /*#__PURE__*/React.createElement("div", {
      style: {
        color: '#666',
        fontSize: 10,
        textTransform: 'uppercase',
        letterSpacing: '0.05em'
      }
    }, "Lab values that show whether it is active"), /*#__PURE__*/React.createElement("div", {
      style: {
        display: 'flex',
        gap: 6,
        flexWrap: 'wrap',
        marginTop: 6
      }
    }, c.measurements.map(measurement => /*#__PURE__*/React.createElement("span", {
      key: measurement.loinc || measurement.label,
      className: "drug-chip"
    }, measurement.label)))));
  })));
}
function NutrigenomicsView() {
  if (!NUTRI_DATA) return /*#__PURE__*/React.createElement(EmptyPanel, {
    title: "Nutrigenomics",
    panel: "nutrigenomics"
  });
  const tierColors = {
    established: '#10b981',
    probable: '#f59e0b',
    emerging: '#8b5cf6'
  };
  return /*#__PURE__*/React.createElement("div", {
    className: "view-content"
  }, /*#__PURE__*/React.createElement("div", {
    className: "view-header"
  }, /*#__PURE__*/React.createElement("div", null, /*#__PURE__*/React.createElement("h2", {
    className: "view-title"
  }, "Nutrition Marker Reference"), /*#__PURE__*/React.createElement("p", {
    className: "view-subtitle"
  }, "Research context for gene\u2013nutrition markers"))), /*#__PURE__*/React.createElement("div", {
    className: "card",
    style: {
      padding: '14px 18px',
      marginBottom: 20,
      color: '#aaa',
      fontSize: 12,
      lineHeight: 1.6
    }
  }, /*#__PURE__*/React.createElement("strong", {
    style: {
      color: '#e5e5e5'
    }
  }, "Use these records as nutrition research background."), " Personal interpretation begins with genotype evidence at each marker. A qualified clinician or dietitian can connect confirmed results with diet or supplement decisions."), /*#__PURE__*/React.createElement("div", {
    className: "nutri-grid"
  }, NUTRI_DATA.map((d, i) => {
    const tc = tierColors[d.evidenceTier] || '#666';
    return /*#__PURE__*/React.createElement("div", {
      key: i,
      className: "nutri-card"
    }, /*#__PURE__*/React.createElement("div", {
      className: "nutri-card-title-row",
      style: {
        display: 'flex',
        justifyContent: 'space-between',
        alignItems: 'flex-start',
        gap: 10
      }
    }, /*#__PURE__*/React.createElement("div", null, /*#__PURE__*/React.createElement("div", {
      style: {
        color: '#e5e5e5',
        fontWeight: 600,
        fontSize: 14
      }
    }, d.marker), /*#__PURE__*/React.createElement("div", {
      style: {
        display: 'flex',
        gap: 8,
        marginTop: 4,
        alignItems: 'center'
      }
    }, /*#__PURE__*/React.createElement("span", {
      className: "mono-text",
      style: {
        color: '#3b82f6'
      }
    }, d.gene), /*#__PURE__*/React.createElement("span", {
      className: "mono-text"
    }, d.rsid), d.status && /*#__PURE__*/React.createElement("span", {
      className: "genotype-badge"
    }, d.status))), /*#__PURE__*/React.createElement("span", {
      className: "badge",
      style: {
        background: tc + '18',
        color: tc,
        borderColor: tc + '30'
      }
    }, d.evidenceTier)), /*#__PURE__*/React.createElement("div", {
      style: {
        color: '#666',
        fontSize: 10,
        textTransform: 'uppercase',
        letterSpacing: '0.05em',
        marginTop: 12
      }
    }, "What research reports"), /*#__PURE__*/React.createElement("div", {
      style: {
        color: '#999',
        fontSize: 12,
        lineHeight: 1.6,
        marginTop: 5
      }
    }, d.recommendation));
  })));
}
function Sidebar({
  active,
  onNav
}) {
  let lastSection = '';
  return /*#__PURE__*/React.createElement("div", {
    className: "sidebar"
  }, /*#__PURE__*/React.createElement("div", {
    className: "sidebar-logo"
  }, /*#__PURE__*/React.createElement("img", {
    className: "sidebar-logo-icon",
    alt: "Genomi",
    src: "__GENOMI_LOGO_DATA_URL__"
  }), /*#__PURE__*/React.createElement("span", {
    className: "sidebar-logo-text"
  }, "Genomi"), /*#__PURE__*/React.createElement("span", {
    className: "sidebar-logo-version"
  }, "v0.4")), /*#__PURE__*/React.createElement("nav", {
    className: "sidebar-nav"
  }, AVAILABLE_NAV.map(item => {
    const showSection = item.section !== lastSection;
    lastSection = item.section;
    return /*#__PURE__*/React.createElement(React.Fragment, {
      key: item.id
    }, showSection && /*#__PURE__*/React.createElement("div", {
      className: "sidebar-section-label"
    }, item.section), /*#__PURE__*/React.createElement("div", {
      className: `nav-item ${active === item.id ? 'active' : ''}`,
      onClick: () => onNav(item.id)
    }, /*#__PURE__*/React.createElement("span", {
      className: "nav-icon"
    }, item.icon), /*#__PURE__*/React.createElement("span", null, item.label)));
  })), /*#__PURE__*/React.createElement("div", {
    className: "sidebar-footer"
  }, "Experimental \xB7 Research use only", /*#__PURE__*/React.createElement("br", null), "Clinical confirmation supports health decisions", RENDERED_AT && /*#__PURE__*/React.createElement("span", {
    className: "timestamp"
  }, "rendered ", RENDERED_AT)));
}
function MobileNav({
  active,
  onNav
}) {
  return /*#__PURE__*/React.createElement("nav", {
    className: "mobile-nav",
    "aria-label": "Dashboard pages"
  }, AVAILABLE_NAV.map(item => /*#__PURE__*/React.createElement("button", {
    key: item.id,
    className: `mobile-nav-item ${active === item.id ? 'active' : ''}`,
    onClick: () => onNav(item.id)
  }, item.label)));
}
function App() {
  const [view, setView] = React.useState(AVAILABLE_NAV[0] && AVAILABLE_NAV[0].id || 'overview');
  const [tweaks, setTweaks] = React.useState(TWEAK_DEFAULTS);
  const mainRef = React.useRef(null);
  const accent = ACCENT_MAP[tweaks.accentColor] || ACCENT_MAP.green;
  React.useEffect(() => {
    document.documentElement.style.setProperty('--green', accent.primary);
  }, [accent.primary]);
  const navigate = nextView => {
    setView(nextView);
    window.requestAnimationFrame(() => {
      if (mainRef.current) mainRef.current.scrollTo({
        top: 0,
        behavior: 'auto'
      });
    });
  };
  const viewLabel = NAV_ITEMS.find(n => n.id === view)?.label || 'Overview';
  const renderView = () => {
    switch (view) {
      case 'overview':
        return /*#__PURE__*/React.createElement(OverviewView, {
          onNav: navigate
        });
      case 'variants':
        return /*#__PURE__*/React.createElement(VariantsView, null);
      case 'pharmacogenomics':
        return /*#__PURE__*/React.createElement(PharmacogenomicsView, null);
      case 'health':
        return /*#__PURE__*/React.createElement(HealthMarkersView, null);
      case 'risk':
        return /*#__PURE__*/React.createElement(RiskScoresView, null);
      case 'ancestry':
        return /*#__PURE__*/React.createElement(AncestryView, null);
      case 'nutrigenomics':
        return /*#__PURE__*/React.createElement(NutrigenomicsView, null);
      default:
        return /*#__PURE__*/React.createElement(OverviewView, {
          onNav: navigate
        });
    }
  };
  const setTweak = (k, v) => setTweaks(prev => ({
    ...prev,
    [k]: v
  }));
  return /*#__PURE__*/React.createElement(React.Fragment, null, /*#__PURE__*/React.createElement(Sidebar, {
    active: view,
    onNav: navigate
  }), /*#__PURE__*/React.createElement("div", {
    className: "main",
    ref: mainRef
  }, /*#__PURE__*/React.createElement("div", {
    className: "topbar"
  }, /*#__PURE__*/React.createElement("span", {
    className: "topbar-title"
  }, viewLabel), /*#__PURE__*/React.createElement("div", {
    className: "topbar-right"
  }, /*#__PURE__*/React.createElement("div", {
    className: "topbar-status"
  }, /*#__PURE__*/React.createElement("span", {
    style: {
      color: accent.primary
    }
  }, "\u25CF"), /*#__PURE__*/React.createElement("span", {
    className: "sample-id"
  }, GENOME_SUMMARY?.sampleId || 'Select an active genome'), GENOME_SUMMARY?.genomeBuild && /*#__PURE__*/React.createElement(React.Fragment, null, /*#__PURE__*/React.createElement("span", {
    style: {
      color: '#333'
    }
  }, "\xB7"), /*#__PURE__*/React.createElement("span", null, GENOME_SUMMARY.genomeBuild))))), /*#__PURE__*/React.createElement(MobileNav, {
    active: view,
    onNav: navigate
  }), renderView()), /*#__PURE__*/React.createElement("div", {
    className: "tweaks-panel",
    style: {
      position: 'fixed',
      right: 16,
      bottom: 16,
      zIndex: 100
    }
  }, /*#__PURE__*/React.createElement("details", {
    style: {
      background: 'var(--surface)',
      border: '1px solid var(--border)',
      borderRadius: 10,
      padding: '6px 10px',
      color: 'var(--text3)',
      fontSize: 11
    }
  }, /*#__PURE__*/React.createElement("summary", {
    style: {
      cursor: 'pointer'
    }
  }, "Genomi Tweaks"), /*#__PURE__*/React.createElement("div", {
    style: {
      marginTop: 8,
      display: 'flex',
      flexDirection: 'column',
      gap: 6
    }
  }, /*#__PURE__*/React.createElement("label", {
    style: {
      display: 'flex',
      justifyContent: 'space-between',
      gap: 8
    }
  }, "Accent", /*#__PURE__*/React.createElement("select", {
    value: tweaks.accentColor,
    onChange: e => setTweak('accentColor', e.target.value)
  }, /*#__PURE__*/React.createElement("option", {
    value: "green"
  }, "green"), /*#__PURE__*/React.createElement("option", {
    value: "blue"
  }, "blue"), /*#__PURE__*/React.createElement("option", {
    value: "purple"
  }, "purple"), /*#__PURE__*/React.createElement("option", {
    value: "amber"
  }, "amber"))), /*#__PURE__*/React.createElement("label", {
    style: {
      display: 'flex',
      justifyContent: 'space-between',
      gap: 8
    }
  }, "Show support", /*#__PURE__*/React.createElement("input", {
    type: "checkbox",
    checked: !!tweaks.showSupport,
    onChange: e => setTweak('showSupport', e.target.checked)
  })), /*#__PURE__*/React.createElement("label", {
    style: {
      display: 'flex',
      justifyContent: 'space-between',
      gap: 8
    }
  }, "Compact cards", /*#__PURE__*/React.createElement("input", {
    type: "checkbox",
    checked: !!tweaks.compactCards,
    onChange: e => setTweak('compactCards', e.target.checked)
  }))))));
}
ReactDOM.createRoot(document.getElementById('root')).render(/*#__PURE__*/React.createElement(App, null));