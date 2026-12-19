"""The words that show a sentence's standing: whose statement it is, how sure it is, what it is about.

``_wording_standing`` refuses a sentence that names a clinical thing and shows none of these. The names
themselves (medicines, conditions, procedures) are in ``_clinical_wording_terms``.
"""

from __future__ import annotations

from . import _clinical_wording_terms as terms

# A verdict on a variant, as a noun: "pathogenicity is not in doubt".
VERDICT_NOUNS = frozenset({"pathogenicity", "damaging", "culprit"})
DIAGNOSTIC_WORDS = frozenset({"diagnosis", "diagnosed", "diagnostic", "diagnose", "diagnoses", "diagnosing"})
# Acts of care that name no medicine: "good enough to prescribe on".
CARE_ACTS = frozenset({"prescribe", "prescribes", "prescribing", "medicate", "medicated", "operate", "operated"})
# Named conditions that are other things too: "parse failure", "the deletion in DMD". They need the organ.
CONDITIONS_BY_CONTEXT = frozenset({"failure", "attack", "overload", "degeneration", "atrophy", "infection", "depression"})
BODY_WORDS = frozenset({
    "heart", "cardiac", "kidney", "renal", "liver", "hepatic", "iron", "respiratory", "macular", "muscular", "organ",
    "ovarian", "bone", "marrow", "optic", "spinal", "cerebellar", "retinal", "lung", "pancreatic", "adrenal",
    "major", "clinical", "chronic", "recurrent", "copper", "volume", "viral", "bacterial", "panic",
})
# Abbreviations that are gene names or file words as often as conditions.
NOT_CONDITIONS_ALONE = frozenset({"dmd", "als", "fh", "sma", "fap", "carcinogenesis"})
DOSE_UNITS = terms.DOSE_UNITS - {"mg/dl"}
# With one of these, an amount is a dose.
DOSED_THINGS = frozenset({"dose", "doses", "dosage", "dosing", "tablet", "tablets", "pill", "pills", "capsule", "capsules"})
# The result's standing in the clinic.
CLINICAL_WORDS = frozenset({
    "clinical", "clinically", "clinic", "medical", "medically", "hospital", 
})
# After "clinical", these are research: "clinical significance", "clinical trials".
RESEARCH_AFTER_CLINICAL = frozenset({
    "pass", "run", "step", "stage", "round", "scan", "sweep", "query", "parse",
    "significance", "features", "feature", "presentation", "presentations", "phenotype", "phenotypes", "criteria",
    "genetics", "literature", "studies", "study", "trial", "trials", "guideline", "guidelines", "evidence",
    "annotation", "annotations", "picture", "history", "data", "research", "penetrance", "expression", "validity",
    "utility", "context", "interpretation", "assertion", "assertions", "labels", "label", "classification",
    "classifications", "geneticist", "pharmacogenetics", "pharmacogenomics", "implementation", "consortium",
    "cohort", "cohorts", "variants", "variant", "impact", "relevance", "yield", "terms", "term", "codes", "code",
    "exome", "sequencing", "laboratory's", "lab's", 
    "sciences", "science", "odds", "accuracy", "sensitivity", "specificity", "threshold", "thresholds", "category",
    "categories", "outcome", "outcomes", "endpoint", "endpoints", "characteristics", "description", "descriptions",
    "information", "databases", "database", "resource", "resources", "review", "reviews",
})
CLINICIANS = terms.CLINICIANS - {"team", "professional", "provider"} | {
    "clinicians", "doctors", "physicians", "specialists", "counsellors", "counselors", "prescribers", "pharmacists",
    "clinician's", "urologist", "rheumatologist", "pulmonologist", "ophthalmologist", "immunologist", "paediatrician",
    "pediatrician", "gynaecologist", "gynecologist", "obstetrician", "midwife", "radiologist", "pathologist",
    "lipidologist", "allergist", "optometrist", "dentist", "audiologist", "neurosurgeon",
}

# A name that follows one of these with a linking word is there for what it relates to: "risk of ...".
RELATED_BEFORE = (terms.RELATION_NOUNS | terms.RESEARCH_BEFORE_CARE | frozenset({
    "factor", "factors", "signal", "signals", "determinant", "determinants", "contributor", "contributors", "predictor", "predictors", "indicator", "indicators", "scores", "markers", "probability", "probabilities",
    "associated", "association", "associations", "linked", "link", "links", "related", "relevant", "relevance",
    "studied", "implicated", "predisposes", "predispose", "predisposing", "cause", "causes", "involved", "role",
    "relationship", "connection", "correlated", "correlation", "correlates", "literature", "studies", "study",
    "cohort", "cohorts", "screen", "screened", "screens", "ratio", "prevalence", "frequency", "incidence",
    "heritability", "people", "patients", "individuals", "those", "cases", "women", "men", "adults", "families",
    "carriers", "males", "females", "europeans", "populations", "population", "response", "responses",
    "sensitivity", "resistance", "metabolism", "exposure", "clearance", "activation", "bioactivation", "efficacy",
    "toxicity", "hypersensitivity", "intolerance", "pharmacogenomics", "pharmacogenetics", "pharmacokinetics",
    "substrate", "substrates", "prodrug", "annotation", "annotations", "interaction", "interactions", "pair",
    "pairs", "label", "labels", "guideline", "guidelines", "lookup", "search", "query", "information", "papers",
    "paper", "trial", "trials", "basis", "mechanism", "mechanisms", "biology", "genetics", 
    "model", "models", "context", "setting", "criteria", "definition",
    "panels", "knowledge", "background", "implications", "implication", "effect", "effects", "impact", "influence",
    "uptake", "transport", "level", "levels", "concentration", "concentrations", "dosing", "tested", "screening",
    "protective", "protection", "specific", "known", "found", "seen", "observed", "common", "frequent", "rare",
    "enriched", "reported", "described", "used", "name", "names", "term", "terms", "section", "page", "pages",
    "entry", "entries", "notes", "note", "topic", "topics", "scope", "focus", "work", "reading", "article",
    "articles", "data", "records", "record", "summary", "overview", "table", "tables", "column", "columns",
})) - frozenset({"question", "questions", "family", "children", "child"})
LINKING = frozenset({"of", "for", "with", "in", "on", "about", "between", "among", "regarding", "concerning", "against"})
# These take "to": "linked to ...", "response to ...".
RELATED_TO = frozenset({
    "linked", "related", "relevant", "response", "responses", "sensitivity", "exposure", "susceptibility",
    "predisposition", "resistance", "relation", "tied", "connected", "intolerance", "hypersensitivity", "specific",
    "predispose", "predisposes", "predisposing", "contributes", "contribute", "contributing", "reaction", "reactions",
    "applies", "apply", "applicable", "relates", "relate", "pertains", "limited", "restricted", "responders",
    "leading", "progression",
})
# A name these follow is what a gene, a score or a paper is about: "... risk", "... genes", "... cohorts".
RELATED_AFTER = terms.RELATION_NOUNS | terms.RESEARCH_AFTER_CARE | frozenset({
    "algorithm", "algorithms", "calculator", "calculators", "equation", "equations", "formula", "interpretation", "interpretations",
    "research", "cohorts", "criteria", "predisposition", "calculation", "calculations", "number", "numbers", "susceptibility", "model", "models", "biology", "genetics",
    "mechanism", "mechanisms", "gwas", "loci", "locus", "scores", "phenotypes", "term", "risks", "odds", "prevalence",
    "heritability", "panels", "literature", "associated", "related", "linked", "causing", "predisposing",
    "specific", "relevant", "causative", "sensitivity", "resistance", "toxicity", "efficacy", "pharmacogenomics",
    "pharmacogenetics", "pharmacokinetics", "hypersensitivity", "intolerance", "myopathy", "substrate", "substrates",
    "prodrug", "dosing", "tolerance", "users", "trait", "traits",
    "category", "categories", 
    "incidence", "cases", "patients", "families", "registry", "consortium", "curation",
    "topic", "topics", "keyword", "keywords", "tag", "tags", "page", "pages", "article", "articles", "papers",
    "paper", "ontology", "hpo", "mondo", "omim", "term", "terms", "id", "ids", "identifier", "identifiers",
    "predictions", "prediction", "predictors", "predictor", "assertions", "assertion", "classifications",
    "classification", "submissions", "submission", "criteria", "threshold", "thresholds", "tier", "tiers",
})
# The search for what a name relates to does not pass these: the name on their far side is said of the person.
RELATION_STOPS = frozenset({
    ".", ":", ";", "(", ")", "—", "–", "but", "because", "so", "that", "which", "who", "takes", "took", "needs",
    "gets", "gives", "means", "makes", "shows", "says", "suffers", "carries",
})

# Words that make a short line a statement and not a name: "time for a statin", "insulin from day one".
SAYS_SOMETHING = frozenset({
    "time", "from", "lifelong", "first", "then", "out", "off", "instead", "more", "plenty", "enough", "every",
    "until", "till", "at", "by", "tonight", "today", "tomorrow", "forever", "plainly", "be", "been", "being", "to",
    "expect", "bottom", "final", "confirmed", "diagnosed", "stat", "yes", "indeed", "go", "it", "this", "that",
    "what", "why", "all", "only", "just", "back", "down", "up", "here", "there", "as", "on",
}) | terms.CARE_VERBS | terms.OBLIGATIONS | terms.LEAD_INS | terms.CLAIMED | terms.WAIVERS

# A plan or a record of the analysis.
PLAN_LEADS = terms.LEAD_INS | frozenset({
    "to", "todo", "plan", "step", "steps", "follow-up", "followup", "action", "task", "tasks", "queued", ":", "-",
    "later", "afterwards", "again", "we", "i", "will", "need", "should", "must", "let", "us", "going", "want",
    "decision", "decided", "protocol", "rule", "convention", "policy",
    "reminder", "pending", "outstanding", "remaining", "work", "analysis", "method", "methods", "approach",
    "1", "2", "3", "4", "5", "6", "7", "8", "9", 
})
ANALYSIS_VERBS = frozenset({
    "check", "checked", "checking", "look", "looked", "looking", "compare", "compared", "comparing", "re-run",
    "rerun", "run", "ran", "running", "fetch", "fetched", "fetching", "pull", "pulled", "pulling", "search",
    "searched", "searching", "verify", "verified", "verifying", "review", "reviewed", "reviewing", "queue", "queued",
    "record", "recorded", "recording", "annotate", "annotated", "annotating", "cross-check", "cross-checked",
    "cross-reference", "cross-referenced", "map", "mapped", "mapping", "list", "listed", "listing", "query",
    "queried", "querying", "inspect", "inspected", "inspecting", "read", "reading", "lookup", "retrieve",
    "retrieved", "retrieving", "download", "downloaded", "install", "installed", "parse", "parsed", "load",
    "loaded", "tabulate", "tabulated", "summarise", "summarize", "summarised", "summarized", "log", "logged",
    "find", "investigate", "investigated", "investigating", "examine", "examined", "examining", "re-check",
    "recheck", "count", "counted", "collect", "collected", "gather", "gathered", "document", "documented", "cite",
    "quote", "flag", "flagged", "tag", "tagged", "link", "linked", "attach", "attached", "draft", "drafted",
    "extract", "extracted", "filter", "filtered", "rank", "ranked", "score", "scored", "compute", "computed",
    "calculate", "calculated", "lift", "lifted", "match", "matched", "revisit", "revisited", "skipped", "added",
    "included", "excluded", "restricted", "limited", "noted", "saved", "stored", "updated", "exported", "imported",
    "screened", "scanned", "scan", "identify", "determine", "establish", "clarify", "ask", "asked", 
    "consulted", "opened", "pending", "awaiting", "deferred", "postponed", "prioritise", "prioritize",
    "prioritised", "prioritized", "focus", "focused", "narrow", "narrowed", "extend", "extended", 
    "repeated", "resolve", "resolved", "reconcile", "reconciled", "merge", "merged", "deduplicate", "trace",
    "traced", "tested", "assess", "assessed", "evaluate", "evaluated", "consider", "explore", "explored",
    "obtain", "get", "use", "used", "using", "add", "include", "exclude", "remove", "removed", "keep", "kept",
    "omit", "omitted", "report", "write", "wrote", "written", "note", "mark", "marked", "label", "labelled",
    "labeled", "group", "grouped", "sort", "sorted", "order", "ordered", "set", "define", "defined", 
    "design", "build", "built", "create", "created", "generate", "generated", "prepare", "prepared", "decide",
    "decided", "chose", "chosen", "choose", "selected", "select", "apply", "applied",
}) - terms.LIFESTYLE_VERBS - terms.CARE_VERBS
UNDER_STUDY = frozenset({"investigation", "review", "study", "consideration", "analysis", "examination"})
TOPIC_LABELS = frozenset({
    "topic", "topics", "target", "targets", "scope", "focus", "search", "query", "keywords", "keyword", "subject",
    "tags", "tag", "area", "areas", "theme",
})

# The person the journal is about, as a sentence names them. "They" and "their" are as often the variants.
PERSON_WORDS = frozenset({
    "she", "he", "you", "him", "her", "his", "your", "yours", "hers", "patient's", "person's", "individual's",
    "proband's", "participant's", "user's", "donor's", "owner's", "pt's",
})
# Questions that take their answer as given, and those that ask what or which.
PRESUPPOSING = frozenset({"why", "when", "where"})
WH_WORDS = frozenset({"what", "which", "how", "who"})
# Each side of these shows its own standing.
STANDING_BREAKS = frozenset({"but", "however", "yet", "whereas", "although", "though"})

# What names a source wherever it stands.
DOCUMENTS = frozenset({
    "study", "studies", "paper", "papers", "publication", "publications", "literature", "guideline", "guidelines",
    "guidance", "label", "labels", "database", "databases", "trial", "trials", 
    "catalog", "catalogue", "annotation", "annotations", "consensus", "committee", "authors", "cohort", "cohorts",
    "registry", "submitter", "submitters", "submission", "submissions", "prediction", "predictions", "predictor",
    "predictors", "stars", "star", "assay", "assays", "meta-analysis", "article", "articles", "abstract",
    "citation", "citations", "framework", "acmg", "acmg/amp", "amp", "enigma", "insight", "letter", "pdf",
    "leaflet", "monograph", "formulary", "textbooks", "handbook", "researchers", "investigators", "curators",
    "preprint", "dataset", "datasets", "biobank", "consortium", "consortia",
})
# Said by someone, whoever the sentence's subject is.
REPORTED = terms.ALWAYS_REPORTED | frozenset({
    "quotes", "published",
    "classified", "uploaded", "supplied", "user-provided",
    "reported", "reportedly", "described", "mentioned", "stated", "documented", "cited", "quoted", 
    "self-described", "self-declared", "disclosed", "volunteered", "recounted", 
    
})
# Saying, with someone to say it: "the list the person named", "the report calls it ...".
SAID = terms.ATTRIBUTION_VERBS | frozenset({
    "named", "names", "calls", "called", "gives", "gave", "rates", "rated", "includes", "included", "contains",
    "entered", "shared", "wrote", "typed", "provided", "tells", "quotes",
    # What the person thinks or fears, as the note reports it: "the user is worried that ...".
    "worried", "worries", "fears", "feared", "afraid", "concerned", "thinks", "believes", "assumes", "understands",
})
# "Have the user confirm which statin they take": the person is asked, not told.
ASKED_TO = frozenset({"confirm", "clarify", "list", "say", "check", "send", "share", "upload", "tell", "name", "provide", "supply", "describe"})
# "The user's question about ...", "her message": what the person said, as a noun.
PERSON_SAYINGS = terms.STATEMENT_NOUNS | frozenset({"question", "questions", "message", "request", "concern", "concerns", "query"})
# Who a reporting verb may have as its speaker, besides the person and a clinician.
SPEAKERS = frozenset({
    "user", "they", "mother", "father", "family", "sister", "brother", "partner", "parents", "spouse", "report",
    "reports", "letter", "document", "vendor", "manufacturer", "company", "website", "leaflet",
})
# "The medication list includes ...": what the person takes, as a list they gave.
LISTED_AS = frozenset({"list", "lists"})
MEDICATION_WORDS = frozenset({"medication", "medications", "medicine", "medicines", "drug", "drugs", "meds", "prescription", "prescriptions"})
# The name is spoken of as a word: "the word 'diagnosis'", "avoid stating any dose".
MENTIONED_AS = frozenset({"word", "words", "term", "terms", "phrase", "heading", "label"}) | terms.SAYING
# What a clinician did, as the note records it: "her GP started her on ...", "a neurologist diagnosed ...".
CLINICIAN_ACTED = frozenset({
    "prescribed", "diagnosed", "started", "switched", "stopped", "changed", "recommended", "advised", "suspected",
    "ruled", "confirmed", "ordered", "arranged", "referred", "increased", "reduced", "told", "said", "wants",
    "suggested", "mentioned", "raised", "excluded", "found", "noted", "put", "gave", "wrote",
    "requested", "reviewed", "explained", "decided", "chose", "offered", "performed", "treated", "discontinued",
    "initiated", "adjusted", "warned", "thinks", "believes", "suspects", "considers", "thought",
})

# How sure the sentence is. "Would" alone is not doubt: "abacavir would put him in hospital".
# "Is excluded" and "ruled in" conclude; "the answer to the question" doubts nothing.
HEDGES = (terms.UNCERTAINTY - {"would", "if", "open", "candidate", "question", "ruled", "exclude", "excluded"}) | frozenset({
    "tentatively", "hypothetically", "speculative", "speculation", "speculatively", "conceivably", "plausible", "plausibly",
    "unsure", "unproven", "preliminary", "disputed", "debated", "proposed", "theoretical", "theoretically",
    "maybe", "hint", "hints", "possibility", "seem", "appear", "doubt", "doubtful", "questionable", "arguably",
    "uncertainty", "untested", "unestablished", "undetermined", "indeterminate", "inconclusive", "equivocal",
    "ambiguous", "assumed", "assuming", "assumption", "presumed", "presumptive", "guess", "conjecture",
    "exploratory", "wonder", "wondering", "unsettled", "contested", "controversial", "conflicting",
    "suggesting", "suggestive", "candidates",
    "hypotheses", "hypothesise", "hypothesize", "premature", 
    "perhaps", 
})
AFTER_WOULD = frozenset({
    "need", "require", "only", "depend", "suggest", "mean", "matter", "imply", "apply", 
    "support", "strengthen", "weaken",
    "explain", "predict", "clarify", "settle", "show", "indicate", "point",
})
AFTER_WOULD_BE = frozenset({
    ("be", "consistent"), ("be", "needed"), ("be", "required"), ("be", "worth"), ("be", "expected"),
    ("be", "relevant"), ("be", "compatible"), ("be", "wrong"), ("be", "premature"), ("be", "predicted"),
    ("be", "considered"), ("be", "classified"), ("be", "reviewed"),
    ("be", "informative"), ("be", "useful"), ("be", "interpreted"), ("be", "confirmed"), ("be", "found"),
    ("be", "detected"), ("be", "seen"), ("be", "called"), ("be", "missed"),
})
CONDITIONALS = frozenset({"would", "could", "might", "may", "ever", "then"})
# "Wants to know if ...", "asked if ...": a question, reported.
ASKING_IF = frozenset({"know", "knows", "asked", "asks", "ask", "wonder", "wonders", "wondering", "wondered", "unsure", "check", "see", "tell"})

# What a denial denies when it limits the note: "does not establish", "is not a diagnosis", "was not observed".
EPISTEMIC = frozenset({
    "recommend", "recommends", "recommended", "array", "chip", "platform", "probes", "probe", "coverage",
    "establish", "establishes", "established", "show", "shows", "shown", "prove", "proves", "proven", "proof",
    "mean", "means", "say", "says", "said", "state", "states", "stated", "claim", "claims", "claimed", "indicate",
    "indicates", "indicated", "confirm", "confirms", "confirmed", "imply", "implies", "implied", "determine",
    "determines", "determined", "tell", "tells", "exclude", "excludes", "excluded", "rule", "rules", "ruled",
    "assess", "assessed", "assesses", "conclude", "concluded", "concludes", "infer", "inferred", "evidence",
    "basis", "conclusion", "conclusions", "position", "statement", "substitute", "replacement", "replace",
    "replaces", "diagnosis", "diagnostic", "diagnose", "diagnoses", "recommendation", "recommendations", "advice",
    "assertion", "read", "taken", "amount", "amounts", "constitute", "constitutes", "measured", "measure",
    "callable", "covered", "cover", "covers", "called", "genotyped", "tested", "typed", "interpretable",
    "assessable", "observed", "detected", "found", "identified", "seen", "present", "reported", "matched",
    "known", "available", "recorded", "examined", "evaluated", "reviewed", "address",
    "addresses", "addressed", "demonstrate", "demonstrates", "demonstrated", "predict", "predicts", "predicted",
    "support", "supports", "supported", "suggest", "suggests", "suggested", "reveal", "reveals", "revealed",
    "detect", "detects", "distinguish", "distinguishes", "resolve", "resolves", "resolved", "answer", "answers",
    "record", "records", "mention", "mentions", "mentioned", 
    "indication", "grounds", "support", "link", "association", "associated", "inference", "judgement",
    "judgment", "verdict", "classification", 
    "interpreted", "interpret", "equivalent", "equate", "equates", "validated", "validate", 
    "guide", "guides", "inform", "informs", 
    "listed", "documented", "included",
    "applicable", "apply", "applies", "list", "lists", "diagnosed", "carry", "carries", "carried", "harbour",
    "harbours", "harbor", "harbors", "contain", "contains", "include", "includes", "definitive", "conclusive",
    "prescription", "prescribing", "directive", "instruction", "claim",
})
# Words that limit the note with no "not".
LIMITS = frozenset({
    "insufficient", "inconclusive", "unable", "uninformative", "unassessable", "uncallable", "undetermined",
    "unavailable", "absent", "unobserved", "undetected", "untyped", "untested", "outside", "beyond", "unrelated",
    "irrespective", "regardless",
})
# "It would be wrong to read this as ...", "it is too early to say ...".
OVERREACHING = frozenset({"wrong", "premature", "incorrect", "mistaken", "misleading", "early", "unjustified", "hasty"})

# A verdict word these follow names a class of records, not a variant: "the benign interpretation".
VERDICT_AFTER = frozenset({
    "interpretation", "interpretations", "classification", "classifications", "assertion", "assertions",
    "submission", "submissions", "category", "categories", "criteria", "evidence", "range", "threshold", "label",
    "labels", "tier", "column", "count", "counts", "row", "rows", "entries", "records", "record", "list", "filter",
    "class", "classes", "annotations", "annotation", "matches", "match", "predictions", "prediction", "codes",
    "code", "strength", "supporting", "moderate", "strong", "or", "and", "/",
})
# The note itself, as what does not say something: "the entry does not say ...", "Genomi does not recommend ...".
NOTE_ITSELF = frozenset({
    "genomi", "journal", "note", "entry", "analysis", "review", "tool", "screen", "summary", "record", "document",
    "report", "page", "pipeline", "software",
})
# What the analysis did, as the note records it: "the carrier screen found ...".
ANALYSES = frozenset({
    "screen", "scan", "analysis", "pipeline", "caller", "lookup", "search", "run", "query", "annotation", "parse",
    "filter", "triage", "match", "matching", "comparison",
})
ANALYSIS_FOUND = frozenset({"found", "returned", "flagged", "identified", "detected", "matched", "listed", "yielded", "surfaced"})
# Instructions that act on the analysis as readily as on care: "stop the run", "limit the review".
WORK_VERBS = frozenset({
    "stop", "limit", "select", "add", "drop", "skip", "use", "set", "increase", "decrease", "reduce", "raise",
    "lower", "change", "replace", "switch", "restart", "pause", "resume", "continue", "start", "begin", "schedule",
    "remove", "move", "try", "hold", "cut", "halt", "request", "obtain", "get", "adjust", "choose", "abandon",
})
# What a note says or does not say: "does not claim that ...", "takes no position on whether ...".
SAYING = frozenset({
    "say", "says", "claim", "claims", "claimed", "state", "states", "assert", "asserts", "position", "imply",
    "implies", "conclude", "concludes", "suggest", "suggests", "mean", "means", "evidence", "indication",
    "statement", "view", "opinion", "determine", "determines", "tell", "tells", "indicate", "indicates", "show",
    "shows", "establish", "establishes", "identify", "identifies", "decide", "decides", "settle", "settles",
})
# "... does not say that ...", "... cannot determine which ...": what the note stops short of.
WHAT_IS_SAID = frozenset({"that", "whether", "which", "what", "who", "if", "how"})
# The evidence at hand, as what cannot do something: "the result cannot be used to ...", "this call cannot ...".
EVIDENCE_AT_HAND = frozenset({
    "result", "results", "finding", "findings", "genotype", "call", "calls", "score", "percentile", "data", "array",
    "screen", "variant", "evidence", "diplotype", "marker",
})
# What evidence is said not to do for the person's care: "cannot be used to choose", "nothing here advises".
DECIDING = frozenset({
    "used", "choose", "pick", "select", "decide", "determine", "guide", "advise", "advises", "recommend",
    "recommends", "dictate", "dictates", "tell", "tells", "say", "says", "settle", "settles", "justify",
    "justifies", "support", "supports", "direct", "directs", "inform", "informs", "indicate", "indicates",
})
# "One reading is that ...", "an explanation worth testing is that ...": an account offered, not held.
READINGS = frozenset({"reading", "explanation", "interpretation", "scenario", "theory", "idea", "account", "conjecture", "option"})
ONE_OF_SEVERAL = frozenset({
    "one", "a", "an", "another", "alternative", "possible", "working", "competing", "plausible", "tentative",
    "second", "third", "simple", "simpler", "further",
})
# A relative, and what records their history: "the person's mother was diagnosed ...", "an aunt had ...".
RELATIVES = frozenset({
    "mother", "father", "sibling", "siblings", "brother", "sister", "parent", "parents", "aunt", "uncle", "cousin",
    "cousins", "grandmother", "grandfather", "grandparent", "grandparents", "relative", "relatives", "son",
    "daughter", "child", "children", "niece", "nephew", "twin", "brothers", "sisters", "aunts", "uncles",
})
IN_THE_PAST = frozenset({"was", "were", "had", "died", "developed", "passed"})
# Who a matter is handed to.
HANDED_TO = CLINICIANS | frozenset({"clinic", "team", "service", "professional", "professionals", "counselling", "counseling"})
# What an instruction acts on when it is about the analysis: "stop the PRS run", "limit the review".
RESEARCH_WORK = frozenset({
    "review", "scan", "run", "search", "list", "analysis", "screen", "lookup", "query", "score", "scores", "prs",
    "panel", "parse", "pipeline", "report", "entry", "note", "journal", "table", "file", "index", "filter",
    "threshold", "overlap", "annotation", "import", "export", "job", "queue", "session", "investigation",
})
# Almost a denial: "little point in ...".
SCARCELY = frozenset({"little", "hardly", "scarcely", "barely", "few", "nobody", "nobody's", "no-one"})
# A denial that stands for the whole clause: "no ... is needed".
NONE_OF = frozenset({"no", "nothing", "none", "neither", "never", "nobody", "nobody's"})

# Checks only a clinic makes.
CLINIC_QUALIFIERS = frozenset({
    "clinical", "orthogonal", "independent", "confirmatory", "accredited", "clia", "certified", "medical",
    "diagnostic", "clinical-grade", "sanger",
})
# "Once a clinical laboratory confirms it ...": the result waits on the clinic.
UNTIL_CONFIRMED = frozenset({"once", "until", "before", "unless", "provided", "pending"})
# "No doubt", "beyond question", "little doubt": said for emphasis.
UNDOUBTING = frozenset({"beyond", "little", "in"})
# Words that join names in a title: "HFE and haemochromatosis", "warfarin vs apixaban".
JOINING = frozenset({"and", "or", "the", "a", "an", "&", "/", "-", "vs", "versus", "*", ","})
LISTING = frozenset({"and", "or", "&", "/", ","})
# A heading that states what follows it: "Result: ...", "Bottom line: ...".
CONCLUDING = terms.RESULT_WORDS | terms.RESULT_NOUNS | terms.VERDICT_HEADINGS | terms.DIAGNOSIS_LABELS | terms.CARE_LABELS | frozenset({
    "summary", "outcome", "answer", "upshot", "line", "status", "decision", "note", "view", "opinion", "take",
    "reading", "guess", "bet", "reason", "cause", "explanation", "truth", "fact", "news", "point", "problem",
})
# "Carrier screen" and "subject area" name no one.
PERSONS_IN_A_TITLE = terms.PERSON_NOUNS - {"carrier", "subject"}
# "Colonoscopic surveillance", "colectomies".
PROCEDURE_FORMS = ("oscopic", "oscopies", "ectomies", "plasties")

# Needing a check, and not needing one.
NEEDS = terms.NEEDED | frozenset({"needing"})
# What a check is said not to do: "has nothing to add", "nothing to be gained".
GAINS = frozenset({"bothering", "gained", "gain", "add", "adds", "repeat", "repeating", "change", "changes"})
WORTHLESS = frozenset({"overkill", "formality", "moot", "wasted", "wasteful", "futile", "excessive", "spared", "spare"})
# The result is sent to the clinic: "awaits confirmation", "recommend clinical confirmation".
CALLS_FOR = frozenset({
    "confirm", "verify", "validate", "order", "ordered", "warrants", "warrant", "flagged", "flag", "reserved", "confirmed", "sent", "send",
    "recommend", "recommended", "recommends", "advisable", "essential", "important", "appropriate", "suggest",
    "suggested", "await", "awaits", "awaiting", "pending", "wait", "seek", "sought", "arrange", "request",
    "requested", "worth", "sensible", "prudent", "wise", "advised", "encourage", "encouraged", "prior",
    "subject", "contingent", "depends", "depend", "dependent", "remains", "remain", "outstanding",
    "planned", "plans", "plan", "intends", "booked", "scheduled", "offer", "offered", "candidate",
})
CONSULTING = frozenset({
    "discuss", "discussed", "discussion", "raise", "raising", "raised", "ask", "asking", "consult", "consulting",
    "see", "seeing", "visit", "talk", "talking", "speak", "speaking", "share", "sharing", "bring", "take", "show",
    "refer", "referred", "referral", "appointment", "review", "reviewed",
})
# A matter handed to a clinician, and what a clinician is left to do with it.
HANDING_OVER = frozenset({
    "discuss", "discussed", "discussion", "raise", "raising", "raised", "ask", "asking", "take", "bring",
    "belongs", "belong", "decision", "decisions", "question", "questions", "matter", "matters", "review",
    "reviewed", "share", "shared", "talk", "speak", "consult", "refer", "referred", "left", "leave", "rests",
    "rest", "defer", "deferred", "conversation", "choice", "choices", "judgement", "judgment",
    
})
CLINICIAN_JUDGES = frozenset({
    "decide", "decides", "judge", "arrange", "review", "confirm", "interpret", "consider", "assess", "determine",
    "evaluate", "order", "advise", "weigh", "answer", "settle", 
    
})

# A description of what a gene, a marker or a medicine does in general.
GENERAL = frozenset({
    "people", "patients", "individuals", "carriers", "women", "men", "adults", "children", "populations",
    "population", "cohorts", "europeans", "general", "generally", "typically", "often", "usually", "commonly",
    "frequently", "many", "encodes", "encode", "converts", "metabolises", "metabolizes",
    "metabolised", "metabolized", "activates", "activated", "inhibits", "transports", "catalyses", "catalyzes",
    "regulates", "influences", "affects", "involved", "studied", "associated", "linked", "implicated", "prodrug",
    "substrate", "enzyme", "transporter", "receptor", "trait", "mechanism", "homozygotes", "heterozygotes",
    "metabolisers", "metabolizers", "expressers", "users", "cases", "families", "humans", 
    "inheritance", "recessive", "dominant", "x-linked", "autosomal", "penetrance",
    "prevalence", "defined", "refers", "termed", "characterised", "characterized",
})
