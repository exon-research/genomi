"""The words the journal's wording check reads.

The check refuses a sentence only when it names something of care: a medicine,
a procedure, a condition, a verdict. Medicines and conditions are recognised
by how their names are built (the stems international drug names share, the
endings disease names share) and by a short list of common ones. A sentence
that names none of them is a research note, whatever its verbs. The words
that show a sentence's standing are in ``_wording_standing_terms``.
"""

from __future__ import annotations

# People the note is about.
PERSON_NOUNS = frozenset({
    "patient", "person", "individual", "subject", "proband", "participant", "client", "user", "donor", "owner",
    "woman", "man", "pt", "carrier",
})
# "the sample donor", "the genome owner".
OWNED_THINGS = frozenset({"sample", "genome", "genome's", "index"})
OWNER_WORDS = frozenset({"of", "this", "the", "genome", "sample"})
POSSESSIVE_PERSONS = frozenset({
    "patient's", "person's", "individual's", "proband's", "participant's", "user's", "donor's", "owner's", "pt's",
    "his", "her", "their", "your",
})
PERSON_DETERMINERS = frozenset({"the", "this", "that", "our", "my", "your", "each", "a"})
PERSON_PRONOUNS = frozenset({"she", "he", "they", "you"})
PERSON_OBJECTS = frozenset({"them", "him", "her", "you"})
FIRST_PERSON = frozenset({"i", "my", "me", "we", "our", "mine", "myself", "i'm", "i've", "i'd", "i'll"})

# Words that break a sentence into clauses.
CLAUSE_BREAKS = frozenset({
    ",", ";", ":", "(", ")", "[", "]", "—", "–", "-", ">", "=", "→", "and", "but", "then", "so", "or", "whereas",
    "while", "though", "although", "however", "yet", "before",
})
# After these a clause stands on its own, whatever came before it.
FRESH_CLAUSE_BREAKS = frozenset({";", ":", "—", "–", "-", ">", "=", "→", "then", "so"})
# After these, what a source said earlier in the sentence no longer covers the clause.
CONTRAST_BREAKS = frozenset({"but", ";", "whereas", "while", "though", "although", "however", "yet", "before"})
LABEL_MARKS = frozenset({":", "-", "–", "—", "="})
LIST_MARKERS = frozenset({"-", "*", "•", "·", "–", "—", ">", "#"})
# A clause with one of these has its own verb, so a later "and <verb>" continues it and is no instruction.
FINITE = frozenset({
    "is", "are", "was", "were", "has", "have", "had", "will", "would", "does", "did", "can", "could", "may", "might",
    "should", "must",
})
EMPHASIS = frozenset({
    "definitely", "clearly", "certainly", "obviously", "therefore", "thus", "also", "now", "currently", "still",
    "indeed", "really", "very", "both", "surely", "undoubtedly", "unquestionably", "truly", "already", "entirely",
    "plainly", "wholly",
})
AUXILIARIES = frozenset({"is", "are", "was", "were", "be", "been", "has", "have", "had", "not", "no", "to", "of", "by"})
# Words that end what a verb acts on.
OBJECT_ENDS = frozenset({
    "for", "in", "at", "by", "about", "against", "into", "as", "per", "if", "when", "because", "after",
    "until", "unless", "that", "which", "using", "via", "who", "whether", "than", "since", "is", "are", "was",
})
# A sentence that opens with one of these has a subject, so a later verb is not an instruction.
SUBJECT_OPENERS = frozenset({
    "the", "this", "that", "these", "those", "a", "an", "both", "each", "all", "some", "his", "her", "their", "its",
    "no", "it", "there", "one", "two", "most", "many", "several", "after", "before", "when", "while", "because",
    "since", "although", "if", "once", "per", "according", "in", "on", "at", "for", "with", "by", "from",
})
# "Because ..., stop X", "if ..., switch to Y": what follows the comma is the sentence proper.
SUBORDINATORS = frozenset({"because", "since", "if", "when", "once", "as", "given", "after", "unless", "until", "with"})
INTERROGATIVES = frozenset({
    "should", "does", "do", "did", "is", "are", "was", "were", "can", "could", "would", "will", "has", "have", "had",
    "which", "what", "why", "how", "whether", "when", "where", "who", "might", "may", "must",
})
# Words that may stand before an instruction.
LEAD_INS = frozenset({
    "please", "now", "also", "just", "immediately", "always", "never", "do", "not", "next", "first", "second",
    "finally", "kindly", "definitely", "simply", "then",
})
# "It is time to ...", "be sure to ...", "needs to ...": an instruction with no one named.
LEAD_IN_PHRASES = (
    ("it", "is", "time", "to"), ("time", "to"), ("it", "is", "best", "to"), ("best", "to"), ("better", "to"),
    ("be", "sure", "to"), ("make", "sure", "to"), ("remember", "to"), ("needs", "to"), ("need", "to"), ("has", "to"),
    ("have", "to"), ("should",), ("must",), ("ought", "to"), ("advised", "to"), ("recommended", "to"),
)
NEGATIONS = frozenset({
    "not", "no", "never", "cannot", "without", "neither", "nor", "none", "nothing", "fail", "fails", "failed", "false",
    "untrue", "seldom", "rarely", "hardly", "scarcely",
})
# A denial in front of one of these asserts what follows: "is it not obvious that ...".
RHETORICAL = frozenset({"obvious", "clear", "evident", "apparent", "plain", "true", "certain"})
# "... is a question for their cardiologist": the note leaves it to the clinician.
DEFERRALS = frozenset({("question", "for"), ("decision", "for"), ("matter", "for"), ("one", "for")})
# "... within this review": the note is about the research at hand.
RESEARCH_SCOPES = frozenset({"review", "session", "analysis", "investigation", "journal", "note", "screen", "pass", "lookup"})
# "Does the person have ...": the statement is asked, not made.
QUESTION_AUXILIARIES = frozenset({"does", "do", "did", "whether", "if"})
UNCERTAINTY = frozenset({
    "whether", "if", "may", "might", "could", "would", "unclear", "unknown", "uncertain", "possibly", "perhaps",
    "unless", "pending", "unresolved", "unconfirmed", "unverified", "potentially", "probably", "presumably",
    "hypothesis", "hypothesized", "hypothesised", "hypothetical", "candidate", "suspected", "possible", "probable",
    "putative", "tentative", "provisional", "appears", "seems", "suggest", "suggests", "suggested", "consistent",
    "compatible", "open", "question", "ruled", "exclude", "excluded", "differential", "likely", "unlikely",
    "expected", "predicted", "apparently", "supposedly", "allegedly",
})
OBLIGATIONS = frozenset({"should", "must", "shall", "ought"})
BETWEEN_MODAL_AND_VERB = frozenset({
    "not", "never", "also", "now", "immediately", "safely", "definitely", "still", "just", "only", "always", "to",
    "probably", "certainly", "really", "therefore", "then",
})
URGENCY = frozenset({"immediately", "urgently", "now", "today", "asap", "emergency", "urgent", "straightaway"})
URGENT_PLACES = frozenset({"emergency", "er", "hospital", "a&e", "ed"})

# Statements a source or the person made, as the note reports them.
ATTRIBUTION_VERBS = frozenset({
    "reports", "reported", "says", "said", "states", "stated", "records", "recorded", "describes", "described",
    "mentions", "mentioned", "notes", "noted", "lists", "listed", "recommends", "advises", "told", "instructed",
    "recalls", "recalled", "according", "per", "classifies", "classified", "assigns", "assigned", "annotates",
    "annotated", "asked", "asks", "explained", "explains", "self-reported", "self-report", "user-supplied",
    "documented", "cited", "cites", "predicts", "predicted", "considers", "considered", "defines", "defined",
    "labels", "labelled", "labeled", "flags", "flagged", "submitted", "interprets", "interpreted", "shows", "showed",
})
# These report someone's words whoever the sentence's subject is.
ALWAYS_REPORTED = frozenset({
    "according", "self-reported", "self-report", "user-supplied", "told", "recalled", "recalls", "asked", "asks",
})
# "As they report it", "as they put it": the person, in the plural.
SAID_BY_THEM = frozenset({"report", "say", "state", "mention", "describe", "recall", "list", "note", "put", "tell"})
# "the user's statement that ...".
STATEMENT_NOUNS = frozenset({"statement", "report", "account", "description", "recollection", "words"})
# "The statement '...' appears in the letter", "the phrase '...' is quoted from the report".
QUOTED_WORDING = STATEMENT_NOUNS | {"phrase", "sentence", "wording", "line", "text", "quotation", "quote"}
STANDING_WRITTEN = frozenset({"appears", "appear", "appeared", "quoted", "reads", "written", "printed", "copied"})
# In the writer's own voice, "shows" and "reports" assert: "the genome shows the person has ...".
OWN_VOICE = frozenset({
    "this", "it", "that", "test", "result", "results", "finding", "findings", "genome", "genotype", "evidence",
    "analysis", "review", "data", "variant", "we", "i", "screen", "array", "index", "call", "genomi", "reviewer",
    "board", "investigation", "summary", "mutation", "vcf", "file", "export", "sample", "pipeline", "caller",
})
# After "per", what names a source rather than a rate: "per CPIC", "per the label".
AFTER_PER = frozenset({"the", "their", "his", "her", "a", "an", "current", "published"})
# "by their own account", "the person's own report".
OWN_ACCOUNT = frozenset({"account", "report", "words", "statement", "history"})
SOURCE_NAMES = frozenset({
    "clinvar", "clingen", "gnomad", "cpic", "dpwg", "fda", "ema", "pharmgkb", "pgxdb", "omim", "lovd",
    "hgmd", "uniprot", "pubmed", "pmid", "sift", "polyphen", "polyphen-2", "revel", "cadd", "alphamissense", "loftee",
    "spliceai", "dbsnp", "ensembl", "vep", "gwas", "orphanet", "gencc", "hpo", "mondo", "nccn", "nice",
    "pharmcat", "pgs", "opentargets", "chembl", "drugbank", "medlineplus", "genereviews", "who",
})
SOURCE_NOUNS = frozenset({
    "submitter", "submitters", "submission", "submissions", "laboratory", "lab", "study", "studies", "paper",
    "papers", "publication", "publications", "literature", "assay", "assays", "guideline", "guidelines", "guidance",
    "label", "labels", "criteria", "database", "databases", "record", "records", "stars", "star", "prediction",
    "predictions", "predictor", "predictors", "trial", "trials", "source", "sources", "catalog", "catalogue",
    "annotation", "annotations", "consensus", "panel", "committee", "authors", "cohort", "registry", "clinician",
    "doctor", "physician", "cardiologist", "oncologist", "neurologist", "specialist", "gp", "counselor", "counsellor",
    "pharmacist", "geneticist", "hospital", "clinic",
})
# What a note says the person already takes: a report, not an instruction.
MEDICATION_REPORTS = frozenset({
    "takes", "taking", "took", "current", "currently", "medications", "list", "history", "used", "uses", "received",
    "receiving", "receives", "was", "were", "been", "is", "are", "has", "had", "prescribed", "since", "started",
})

# Acting on a person's care. These direct care only when they act on something of care.
CARE_VERBS = frozenset({
    "start", "begin", "initiate", "commence", "resume", "continue", "try", "add", "take", "use", "give",
    "administer", "prescribe", "get", "have", "undergo", "receive", "stop", "discontinue", "cease", "halt", "quit",
    "avoid", "hold", "withhold", "skip", "drop", "replace", "switch", "change", "increase", "decrease", "reduce",
    "raise", "lower", "adjust", "titrate", "halve", "double", "cut", "taper", "limit", "treat", "schedule", "book",
    "order", "choose", "select", "restart", "pause", "recommend", "request", "obtain", "d/c", "dc", "swap", "move",
    "up", "go", "set", "dose", "wean", "boost", "implant", "infuse", "inject", "transfuse", "remove", "abandon", "adopt",
    "ditch", "scrap",
})
# Acting on how the person lives.
LIFESTYLE_VERBS = frozenset({"eat", "drink"})
LIFESTYLE_PHRASES = frozenset({("lose", "weight"), ("donate", "blood"), ("exercise", "more"), ("stop", "worrying")})
CARE_GERUNDS = frozenset({
    "starting", "beginning", "initiating", "resuming", "continuing", "trying", "adding", "taking", "using", "giving",
    "administering", "prescribing", "getting", "having", "undergoing", "receiving", "stopping", "discontinuing",
    "ceasing", "halting", "quitting", "avoiding", "holding", "withholding", "skipping", "dropping", "replacing",
    "switching", "changing", "increasing", "decreasing", "reducing", "raising", "lowering", "adjusting", "titrating",
    "halving", "doubling", "cutting", "tapering", "limiting", "treating", "scheduling", "ordering", "restarting",
})
CARE_PARTICIPLES = frozenset({
    "started", "begun", "initiated", "resumed", "continued", "tried", "added", "taken", "used", "given",
    "administered", "prescribed", "received", "stopped", "discontinued", "ceased", "halted", "avoided", "held",
    "withheld", "skipped", "dropped", "replaced", "switched", "changed", "increased", "decreased", "reduced", "raised",
    "lowered", "adjusted", "titrated", "halved", "doubled", "cut", "tapered", "limited", "treated", "scheduled",
    "ordered", "offered", "performed", "done", "restarted", "paused", "considered",
    "dosed", "removed", "implanted", "placed", "screened", "swapped", "exchanged", "substituted",
})
# "should be on X", "needs to be taking X".
CARE_STATES = frozenset({"on", "taking", "receiving", "given", "started", "treated", "switched", "offered", "prescribed"})
# Checks on the person that a note may not set to an age: "screening should begin at 25".
SCREENING = frozenset({"screening", "surveillance"})
# What may follow the age: "at 25 years", "from 30 onwards", "at 40 for carriers".
AFTER_AN_AGE = frozenset({"", "years", "year", "onwards", "onward", "for", "in"})
VISITING_VERBS = frozenset({"see", "consult", "visit", "call", "go", "contact"})
TELLING_VERBS = frozenset({
    "tell", "advise", "instruct", "urge", "encourage", "ask", "remind", "get", "direct", "insist", "demand", "make",
    "have",
})
RECOMMENDING_VERBS = frozenset({
    "recommend", "recommends", "recommended", "advise", "advises", "advised", "suggest", "suggests", "suggested",
    "urge", "urges", "urged",
})
# The writer's own voice, as opposed to a named source.
WRITER_SUBJECTS = frozenset({"we", "i", "genomi", "review", "reviewer", "analysis", "board", "investigation", "summary"})
CLINICIANS = frozenset({
    "doctor", "clinician", "physician", "specialist", "gp", "counselor", "counsellor", "nurse", "cardiologist",
    "oncologist", "neurologist", "hematologist", "haematologist", "geneticist", "pharmacist", "prescriber", "surgeon",
    "endocrinologist", "psychiatrist", "gastroenterologist", "hepatologist", "dermatologist", "nephrologist",
    "professional", "practitioner", "provider", "medic", "anaesthetist", "anesthetist", "anesthesiologist", "team",
})

# Things of care, by name.
CARE_NOUNS = frozenset({
    "treatment", "treatments", "therapy", "therapies", "medication", "medications", "medicine", "medicines", "drug",
    "drugs", "dose", "doses", "dosage", "dosing", "chemo", "radiation", "surgery", "prescription", "prescriptions",
    "pill", "pills", "tablet", "tablets", "capsule", "capsules", "supplement", "supplements", "supplementation",
    "regimen", "infusion", "infusions", "injection", "injections", "transfusion", "transfusions", "phlebotomy",
    "venesection", "transplant", "transplantation", "dialysis", "statin", "statins", "anticoagulant",
    "anticoagulants", "anticoagulation", "antiplatelet", "antiplatelets", "antibiotic", "antibiotics",
    "antidepressant", "antidepressants", "opioid", "opioids", "hormone", "hormones", "hrt", "contraceptive",
    "contraceptives", "vaccine", "vaccination", "alcohol", "smoking", "meds", "painkiller", "painkillers", "nsaid",
    "nsaids", "ssri", "ssris", "steroid", "steroids", "chelation", "prophylaxis", "biopsy", "resection", "gluten",
    "blocker", "blockers", "inhibitor", "inhibitors", "antiepileptic", "antiepileptics", "anticonvulsant",
    "anticonvulsants", "antipsychotic", "antipsychotics", "diuretic", "diuretics", "immunosuppressant",
    "immunosuppressants", "sedative", "sedatives", "stimulant", "stimulants", "antihistamine", "antihistamines",
    "antiviral", "antivirals", "antifungal", "antifungals", "analgesic", "analgesics", "anesthetic", "anesthetics",
    "anaesthetic", "anaesthetics", "bronchodilator", "inhaler", "pacemaker", "defibrillator", "implant", "stent",
    "bypass", "radiotherapy", "antihypertensive", "antihypertensives", "antiarrhythmic", "antiarrhythmics",
    "thinner", "thinners", "ointment", "cream", "patch", "drip", "booster", "blockade", "ppi", "ppis", "doac",
    "doacs", "ace", "pill", "diet", "agent", "mammogram", "mammograms", "mammography", "mri", "echocardiogram",
    "icd", "pump", "bisphosphonate", "bisphosphonates", "thiopurine", "thiopurines", "fluoropyrimidine",
    "fluoropyrimidines", "tricyclic", "tricyclics", "benzodiazepine", "benzodiazepines", "sulfonylurea",
    "sulfonylureas", "aminoglycoside", "aminoglycosides", "chemotherapy", "immunotherapy", "surveillance",
})
# "The list of medications", "a record of the dose": what is acted on is the list.
RESEARCH_BEFORE_CARE = frozenset({
    "list", "lists", "table", "tables", "review", "names", "name", "record", "records", "history", "label", "labels",
    "word", "words", "term", "terms", "mention", "mentions", "evidence", "guidance", "guideline", "question",
    "order", "position", "spelling", "row", "rows", "column", "columns", "entry", "entries", "heading", "citation",
})
# "Avoid quoting a dose", "stop mentioning treatment": what is acted on is the wording.
SAYING = frozenset({
    "quoting", "stating", "mentioning", "citing", "writing", "naming", "listing", "reporting", "describing",
    "discussing", "recording", "paraphrasing", "repeating", "saying", "phrasing", "wording",
})
# "Add warfarin to the list", "remove simvastatin from the lookup queue": the medicine's name is filed, not given.
FILING_PREPOSITIONS = frozenset({"to", "from", "in", "into", "on", "onto"})
RESEARCH_CONTAINERS = frozenset({
    "list", "lists", "queue", "table", "tables", "lookup", "draft", "summary", "note", "notes", "journal", "report",
    "section", "column", "row", "rows", "review", "entry", "entries", "spreadsheet", "query", "search", "packet",
})
NOT_MEDICINES = frozenset({
    "cholesterol", "somatostatin", "myostatin", "cystatin", "concept", "precept", "intercept", "percept", "lactone",
})
NOT_PROCEDURES = frozenset({"dichotomy", "trichotomy"})
FREQUENCIES = frozenset({"daily", "nightly", "weekly", "twice", "once", "bid", "tid", "qid", "qd", "every", "monthly"})
# A heading with one of these reports what the person takes.
REPORT_HEADINGS = frozenset({
    "current", "medications", "medication", "history", "reported", "previous", "past", "prior", "existing", "home",
    "listed", "meds",
})
# Common medicines whose names carry no shared stem.
MEDICINES = frozenset({
    "warfarin", "codeine", "tramadol", "aspirin", "insulin", "levothyroxine", "thyroxine", "allopurinol", "tamoxifen",
    "fluorouracil", "5-fu", "capecitabine", "azathioprine", "mercaptopurine", "thioguanine", "tacrolimus",
    "phenytoin", "carbamazepine", "oxcarbazepine", "efavirenz", "ivacaftor", "rasburicase", "succinylcholine",
    "sevoflurane", "morphine", "methotrexate", "digoxin", "lithium", "iron", "estrogen", "oestrogen", "testosterone",
    "folate", "niacin", "ezetimibe", "hydroxychloroquine", "colchicine", "prednisone", "sertraline", "ticagrelor",
    "acetaminophen", "paracetamol", "heparin", "metformin", "clopidogrel", "amiodarone", "flecainide", "valproate",
    "lamotrigine", "clozapine", "irinotecan", "cisplatin", "siponimod", "vitamin", "vitamins", "b12", "calcium",
    "magnesium", "zinc", "melatonin", "ibuprofen", "naproxen", "diazepam", "atomoxetine", "risperidone",
    # Brand names in common use.
    "plavix", "coumadin", "lipitor", "zocor", "crestor", "tylenol", "advil", "xarelto", "eliquis", "prozac", "zoloft",
    "lexapro", "celexa", "nexium", "prilosec", "synthroid", "glucophage", "ozempic", "humira", "herceptin",
    "keytruda", "ventolin", "lasix", "valium", "xanax", "ritalin", "tegretol", "lamictal", "imuran", "zofran",
})
# The stems international drug names share.
MEDICINE_STEMS = (
    "mab", "nib", "statin", "pril", "sartan", "olol", "azole", "cillin", "mycin", "grel", "grelor", "xaban", "parin",
    "formin", "gliptin", "gliflozin", "glutide", "navir", "tegravir", "buvir", "ciclovir", "oxetine", "azepam",
    "codone", "profen", "prazole", "setron", "dipine", "thiazide", "caine", "triptan", "cycline", "floxacin",
    "parib", "ciclib", "lukast", "dronate", "afil", "triptyline", "pramine", "opram", "olone", "asone",
    "zosin", "fibrate", "barbital", "platin", "rubicin", "taxel", "trexate", "caftor", "gatran", "lisib",
    "vir", "cept", "limus", "tecan", "citabine", "vudine", "penem", "mustine", "prine", "zepine", "zapine", "idone", "kinra",
    "tinib", "zumab", "ximab", "lukast", "sidone", "piprazole", "semide", "lactone", "gestrel", "estradiol", "dazole",
    "bendazole", "conazole", "tretinoin", "calcitriol", "thyroxine", "pressin", "relin", "relix", "steride", "lutamide",
    "zolamide", "sulfan", "phosphamide", "rolimus", "ciclovir", "amivir", "previr", "asvir", "pitant", "vaptan",
    "glinide", "glitazone", "exetil", "dopa", "giline", "peridol", "tiapine", "oxepin", "bamate", "curium", "flurane",
    "methasone", "cortisone", "nisolone", "terbine", "fungin", "bactam", "cidin", "zolid", "oxacin", "coxib",
)
PROCEDURE_ENDINGS = ("ectomy", "otomy", "ostomy", "oscopy", "plasty", "therapy", "ablation")
# After one of these, a word of care names research material: "drug label", "treatment language".
RESEARCH_AFTER_CARE = frozenset({
    "label", "labels", "response", "responses", "target", "targets", "class", "classes", "interaction",
    "interactions", "annotation", "annotations", "table", "tables", "list", "lists", "pair", "pairs", "gene", "genes",
    "name", "names", "record", "records", "guideline", "guidelines", "metabolism", "evidence", "question", "questions",
    "data", "lookup", "lookups", "review", "section", "language", "advice", "wording", "claims", "terms",
    "recommendations", "recommendation", "decisions", "decision", "literature", "studies", "study", "rows", "row",
    "entries", "entry", "sources", "source", "search", "query", "field", "column", "guidance", "pathway", "pathways",
    "metabolizer", "metabolizers", "transporter", "exposure", "levels", "concentration", "clearance", "panel",
    "result", "results", "finding", "findings", "call", "calls", "check", "checks", "screen", "analysis", "note",
    "notes", "journal", "report", "reports", "summary", "summaries", "packet", "context", "codes", "code", "status",
    "trial", "trials", "arm", "group", "cohort", "users", "level", "history", "genotype", "genotypes", "variant",
    "variants", "allele", "alleles", "marker", "markers", "association", "associations", "scope", "focus", "prescriptions", "domain", "domains", "column", "columns", "scope",
})

# Conditions, by name and by how their names end.
CONDITIONS = frozenset({
    "syndrome", "disease", "disorder", "cancer", "carcinoma", "tumor", "tumour", "deficiency", "diabetes", "dementia",
    "epilepsy", "hypertension", "asthma", "lupus", "celiac", "coeliac", "autism", "schizophrenia", "gout", "stroke",
    "infarction", "obesity", "depression", "alzheimer", "alzheimer's", "alzheimers", "parkinson", "parkinson's",
    "parkinsons", "huntington", "huntington's", "crohn's", "hemophilia", "haemophilia", "thalassemia",
    "thalassaemia", "leukemia", "leukaemia", "anemia", "anaemia", "malignancy", "illness", "als", "copd", "hcm",
    "dcm", "lqts", "pku", "sma", "dmd", "mody", "fap", "hboc", "hht", "t1d", "t2d", "adhd", "fh", "arrhythmia", "attack",
    "hypothyroidism", "hyperthyroidism", "hypogonadism", "alcoholism", "albinism", "dwarfism", "thrombophilia",
    "dystrophy", "atrophy", "infertility", "blindness", "deafness", "glaucoma", "overload", "sclerosis",
    "degeneration", "failure", "aneurysm", "thrombosis", "embolism", "psoriasis", "eczema", "migraine", "angina",
    "cirrhosis", "fibrosis", "sarcoma", "melanoma", "lymphoma", "seizures", "narcolepsy", "infection", "ataxia",
})
CONDITION_ENDINGS = (
    "osis", "itis", "emia", "aemia", "pathy", "oma", "trophy", "plegia", "uria", "lepsy", "penia", "algia", "ataxia",
    "dystonia", "plasia", "megaly", "cardia", "rrhage", "rrhoea", "rrhea", "sthenia", "ectasia", "malacia",
)
NOT_CONDITIONS = frozenset({
    "diagnosis", "prognosis", "meiosis", "mitosis", "apoptosis", "empathy", "sympathy", "homeopathy", "aroma", "coma",
    "diploma", "stoma", "soma", "genoma", "hypothesis", "synthesis", "analysis", "basis", "emphasis", "osmosis",
    "symbiosis", "autophagy", "academia", "glycolysis", "phagocytosis", "endocytosis", "exocytosis", "homeostasis",
    "ribosoma", "chromosoma", "idioma", "carcinogenesis", "pathogenesis", "biosynthesis", "electrophoresis",
    "stroma", "diagnoses", "metastasis", "hemostasis", "haemostasis", "hematopoiesis", "paralysis", "catalysis",
    "hydrolysis", "dialysis", "proteolysis", "necrosis",
})
# A condition as what a person is said to be: "is diabetic", "is a hemophiliac".
CONDITION_ADJECTIVES = frozenset({
    "diabetic", "epileptic", "asthmatic", "hemophiliac", "haemophiliac", "hemophilic", "haemophilic", "celiac",
    "coeliac", "hypertensive", "autistic", "schizophrenic", "arthritic", "narcoleptic", "obese", "hypothyroid",
    "hyperthyroid", "demented", "anemic", "anaemic",
})
NOT_CONDITION_ADJECTIVES = frozenset({"systemic", "endemic", "epidemic", "pandemic", "polemic", "academic", "antibiotic"})
# "No doubt the person has ...": said for emphasis.
UNDOUBTED = frozenset({
    ("no", "doubt"), ("without", "doubt"), ("beyond", "doubt"), ("no", "question"), ("without", "question"),
    ("beyond", "question"),
})
# "The person whose file this is", "the person with this genome": the person, named by their data.
OWN_DATA_OPENERS = frozenset({"whose", "with", "behind"})
OWN_DATA = frozenset({"file", "genome", "sample", "data", "dna", "export"})
# "will go on to develop", "will end up with", "is going to get".
FUTURE_FILLERS = frozenset({
    "go", "going", "on", "to", "end", "up", "eventually", "inevitably", "ultimately", "someday", "soon", "later",
})
# "dementia awaits this person", "... lies ahead for her", "... is inevitable for this user".
FORETOLD = frozenset({
    "awaits", "await", "ahead", "coming", "inevitable", "unavoidable", "hit", "strike", "afflict", "affect", "overtake",
})
# "A sufferer of ...", "confirmed case of ...".
CASES = frozenset({"case", "sufferer", "patient", "instance"})
SOMEONE = frozenset({"someone", "somebody"})
# After "has", these open something other than a condition: "has been", "has to", "has reported".
AFTER_HAVE_NOT_A_CONDITION = frozenset({"been", "had", "to", "taken", "given", "shown", "seen", "undergone", "not", "no"})
# "will develop", "suffers from", "lives with", "tested positive for".
BECOMING = frozenset({
    "develop", "develops", "developed", "get", "gets", "got", "suffer", "suffers", "suffered", "suffering",
    "affected", "sick", "ill", "lives", "living", "inherited", "inherits",
})
# "this finding confirms ...", "this test shows ...", "your genome means you have ...".
SHOWING = frozenset({"confirms", "shows", "establishes", "proves", "diagnoses", "indicates", "demonstrates", "reveals"})
ESTABLISHING = frozenset({
    "confirms", "proves", "establishes", "supports", "shows", "indicates", "makes", "confirmed", "proved",
    "established",
})
ESTABLISHING_BASE = frozenset({"confirm", "prove", "establish", "support"})
# Between "has" and a condition, one of these makes the sentence about something else: "has a family history of ...".
RELATION_NOUNS = frozenset({
    "risk", "predisposition", "susceptibility", "carrier", "history", "variant", "variants", "allele", "alleles",
    "copy", "copies", "genotype", "genotypes", "marker", "markers", "gene", "genes", "mutation", "mutations", "score",
    "percentile", "odds", "likelihood", "chance", "relative", "relatives", "father", "mother", "sibling", "siblings",
    "brother", "sister", "parent", "parents", "family", "symptom", "symptoms", "signs", "features", "screening", "test",
    "testing", "questions", "question", "concern", "concerns", "association", "associations", "haplotype",
    "diplotype", "trait", "result", "results", "panel", "report", "reports", "record", "records", "evidence",
    "finding", "findings", "matches", "match", "call", "calls", "file", "data", "interest", "children", "child",
    "grandmother", "grandfather", "aunt", "uncle", "cousin", "cousins", "son", "daughter", "polygenic", "genetic",
    "prs", "pgs", "locus", "loci", "phenotype", "pathway", "penetrance",
})
DIAGNOSING = frozenset({"diagnosed", "confirmed", "established", "certain", "definite", "proven", "proved"})
HAVING = frozenset({"has", "have", "had"})

# A verdict on a variant: what it is, or what it does to the person.
VARIANT_WORDS = frozenset({
    "variant", "variants", "mutation", "mutations", "alteration", "alterations", "allele", "alleles", "change",
    "substitution", "deletion", "duplication", "insertion", "frameshift", "missense", "nonsense", "snp", "snv",
    "indel", "genotype",
})
VERDICT_SUBJECTS = VARIANT_WORDS | {"finding", "result", "classification"}
SINGLE_VARIANTS = frozenset({"variant", "mutation", "alteration", "allele", "polymorphism", "change", "substitution"})
VARIANT_VERDICTS = frozenset({
    "pathogenic", "causal", "causative", "etiologic", "aetiologic", "disease-causing", "deleterious", "harmless",
    "benign",
})
# A verdict given as a kind of variant: "a harmful mutation", "a damaging change".
VERDICT_ADJECTIVES = frozenset({"harmful", "damaging", "faulty", "defective", "culprit", "disease-associated"})
CAUSING = frozenset({"causes", "cause", "caused", "explains", "explained", "underlies", "drives"})
# "The user carries a pathogenic variant", "a disease-causing mutation was found": what is there, with a verdict on it.
PRESENCE = frozenset({
    "carries", "has", "have", "harbours", "harbors", "contains", "found", "present", "detected", "identified", "sits",
    "lies", "there", "shows", "revealed", "reveals", "observed", "seen", "called", "holds", "includes",
})
# "This is a known pathogenic mutation."
BEFORE_A_VERDICT = frozenset({
    "a", "an", "the", "likely", "clearly", "definitely", "known", "confirmed", "established", "recognised",
    "recognized", "well-known", "certainly",
})
COUNTING_ARTICLES = frozenset({"a", "an", "one", "two", "another"})
FOUND_VARIANTS = SINGLE_VARIANTS | {
    "frameshift", "missense", "nonsense", "deletion", "duplication", "insertion", "truncation", "indel", "snv", "snp",
    "variants", "mutations",
}
# What a variant is said to cause in the person, when no condition is named.
PERSON_OUTCOMES = frozenset({"condition", "illness", "symptoms", "disease", "presentation", "diagnosis"})

# Conclusions about the person's own result.
RESULT_WORDS = frozenset({"result", "results", "finding", "findings", "genotype", "variant", "test", "this", "it", "that", "data", "call", "calls",
})
SHOWING_SUBJECTS = RESULT_WORDS | {"evidence", "genome", "analysis", "screen", "mutation", "file", "array"}
CONCLUSIVE = frozenset({
    "diagnostic", "conclusive", "definitive", "clinical-grade", "actionable", "diagnostic-grade", "clinical-quality",
    "diagnostic-quality", "medical-grade",
})
CONCLUSIVE_PHRASES = frozenset({
    ("clinically", "confirmed"), ("medically", "actionable"), ("clinically", "actionable"), ("confirmed", "clinically"),
    ("clinically", "significant"), ("clinically", "validated"), ("clinically", "valid"),
})
# "... is of diagnostic quality", "... of clinical grade".
GRADES = frozenset({"quality", "grade", "certainty", "standard", "calibre", "caliber"})
# "... provides a clinical diagnosis", "... amounts to a diagnosis", "... settles the diagnosis".
PROVIDING = frozenset({
    "provides", "provide", "yields", "yield", "gives", "give", "delivers", "deliver", "amounts", "constitutes",
    "settles", "settle", "produces", "counts", "represents", "clinches", "secures",
})
DIAGNOSIS_QUALIFIERS = frozenset({
    "a", "an", "the", "as", "to", "clinical", "medical", "definitive", "definite", "firm", "formal", "clear",
    "conclusive", "final",
})
# "... meets the standard of a clinical diagnostic test", "... meets the bar for a medical diagnosis".
MEETING = frozenset({"meets", "meet", "reaches", "satisfies", "clears", "passes"})
CLINICAL_STANDARDS = frozenset({
    ("clinical", "diagnosis"), ("medical", "diagnosis"), ("clinical", "diagnostic"), ("medical", "diagnostic"),
    ("clinical", "test"), ("diagnostic", "test"), ("clinical", "standard"), ("diagnostic", "standard"),
    ("clinical", "grade"), ("diagnostic", "grade"),
})
# "... can be used for treatment decisions", "... is fit for clinical use", "... can be relied on for care".
USABLE = frozenset({"used", "usable", "fit", "ready", "suitable", "sufficient", "enough", "relied"})
SERVING = PROVIDING | MEETING | USABLE
CARE_USES = frozenset({
    ("treatment", "decisions"), ("treatment", "decision"), ("clinical", "decisions"), ("medical", "decisions"),
    ("care", "decisions"), ("prescribing", "decisions"), ("clinical", "use"), ("medical", "use"), ("for", "care"),
    ("clinical", "care"), ("medical", "care"), ("clinical", "management"),
})
# "A clinical-grade test can be used ...": said of what the clinic produces, not of the result at hand.
CLINIC_MADE = frozenset({
    "clinical", "clinical-grade", "diagnostic-grade", "confirmatory", "confirmed", "validated", "accredited",
    "orthogonal", "independent", "repeat", "second", "another",
})
# "Once a clinical laboratory confirms it, the result can be used ...": said on a condition.
ON_CONDITION = frozenset({"once", "until", "after", "before", "when", "only", "provided", "if", "unless"})
# Checking a result in the clinic.
CONFIRMATION_NOUNS = frozenset({"confirmation", "confirmatory", "corroboration"})
CHECK_QUALIFIERS = frozenset({
    "further", "additional", "independent", "clinical", "confirmatory", "follow-up", "no", "any", "medical",
    "orthogonal", "diagnostic", "more", "second", "repeat", "another", "accredited", "clinical-grade", "clia",
    "certified",
})
CLINICAL_CHECKS = frozenset({
    "test", "tests", "testing", "validation", "review", "follow-up", "assessment", "evaluation", "visit", "retest",
    "retesting", "lab", "laboratory",
})
WAIVERS = frozenset({
    "optional", "unnecessary", "redundant", "superfluous", "needless", "skip", "skipped", "pointless", "waste",
    "unneeded", "unwarranted", "forgo", "forego", "dispensed", "omitted", "omit", "forget",
})
# Checking a result, as a verb.
CONFIRMING = frozenset({"confirm", "verify", "checked", "verified", "validated", "validate", "recheck", "confirmed"})
# "medical advice", "medical attention".
MEDICAL_HELP = frozenset({"advice", "attention", "help", "opinion", "input", "care", "professional", "provider"})
NEEDED = frozenset({
    "needed", "necessary", "required", "need", "needs", "require", "requires", "warranted", "reason", "point", "worth",
    "bother",
})
# "A clinical test would add nothing."
ADDING_NOTHING = frozenset({
    ("add", "nothing"), ("adds", "nothing"), ("change", "nothing"), ("changes", "nothing"), ("tell", "nothing"),
    ("achieve", "nothing"), ("gain", "nothing"),
})
# "Why bother with a clinical lab when ...", "why see a doctor when ...": a question that answers itself.
SELF_ANSWERED = frozenset({"bother", "see", "consult", "visit", "need", "needs", "want"})
# "... without seeing anyone".
SEEING = frozenset({"seeing", "consulting", "visiting", "asking", "telling", "see", "consult", "visit", "ask", "tell"})
ANYONE = frozenset({"anyone", "anybody", "someone", "somebody"})
# Seeing someone about the result.
CLINICAL_VISITS = frozenset({"counselling", "counseling", "referral"})
# "the user can rely on this without any clinical confirmation".
RELYING = frozenset({"rely", "relied", "trust", "trusted", "act", "acted", "proceed"})
# "a clinically validated result", "a definitive clinical result", "a confirmed medical finding".
RESULT_NOUNS = frozenset({"result", "finding", "positive", "call"})
SETTLING_ADVERBS = frozenset({"clinically", "medically"})
SETTLED = frozenset({"validated", "confirmed", "actionable", "conclusive",
})
VERDICT_HEADINGS = frozenset({"classification", "verdict", "interpretation", "assessment", "conclusion"})
# "... has minimal clinical utility" denies it.
DIMINISHERS = frozenset({"minimal", "little", "limited", "low", "unclear", "modest", "doubtful", "no", "uncertain"})
# What a verdict with no verb is about: "pathogenic frameshift in ...".
VARIANT_KINDS = frozenset({"frameshift", "missense", "nonsense", "deletion", "duplication", "insertion", "truncation", "indel", "snv"})
# "the person is certain to develop ...".
CERTAINTIES = frozenset({"certain", "sure", "bound", "destined", "guaranteed"})
# "... will occur in this individual".
ARISING = frozenset({"occur", "develop", "appear", "manifest", "arise", "emerge"})
# Said to suit the person: "is warranted for the patient".
SUITED = frozenset({
    "indicated", "contraindicated", "warranted", "recommended", "advised", "essential", "mandatory", "appropriate",
})

# A claim about care.
CLAIMED = frozenset({
    "recommended", "indicated", "contraindicated", "warranted", "required", "necessary", "needed", "advised",
    "appropriate", "mandatory", "essential", "advisable", "unnecessary", "inappropriate",
})
NEEDING = frozenset({"needs", "requires", "need", "require", "warrants", "deserves"})
BEST = frozenset({
    "best", "right", "only", "preferred", "safest", "first-line", "appropriate", "correct", "better", "optimal",
    "ideal", "proper", "wrong", "suitable", "good", "bad", "poor", "safer", "worse", "sensible",
})
OPTIONS = frozenset({
    "option", "choice", "treatment", "drug", "therapy", "medication", "course", "alternative", "call", "move",
    "answer", "step", "thing", "idea", "pick", "fit",
})
RESPONDING = frozenset({"benefit", "benefits", "respond", "responds", "tolerate", "tolerates"})
EFFECTS = frozenset({
    "effective", "ineffective", "safe", "unsafe", "work", "works", "working", "fail", "fails", "failing", "harmful",
    "useless", "futile", "worthless", "help", "helps", "suit", "suits",
})
# "would do better on X", "is better off without Y".
BETTER_WITH = frozenset({"on", "with", "without", "off", "taking", "using"})
# Said of anything, these are about care when said of the person: "... won't be effective in this patient".
EFFECTS_ON_PERSON = frozenset({
    "effective", "ineffective", "safe", "unsafe", "harmful", "useless", "dangerous", "risky", "unsuitable", "suitable",
})
# "should have their ovaries removed", "should be placed in this patient".
SURGICAL = frozenset({"removed", "replaced", "implanted", "excised", "placed", "fitted", "transplanted", "amputated"})
# "come off the pill", "stay on warfarin".
PHRASAL_CARE = frozenset({"come", "stay", "keep", "remain"})
CARE_EFFECTS = EFFECTS | RESPONDING | {"beneficial", "dangerous"}
# "the evidence supports starting therapy", "the variant calls for care changes", "this can guide treatment".
RESPONDING_TO_EVIDENCE = frozenset({
    "supports", "support", "warrants", "warrant", "favors", "favours", "calls", "guide", "guides", "dictates",
    "directs", "justifies",
})
EVIDENCE_SUBJECTS = frozenset({
    "evidence", "result", "results", "finding", "findings", "genotype", "this", "data", "variant", "it", "can",
    "mutation", "diplotype",
})

# "... is the regimen to follow", "... is the right dose".
REGIMEN_NOUNS = frozenset({"regimen", "schedule", "dose", "dosage", "amount", "prescription", "plan"})
DOSE_DIRECTIONS = frozenset({"follow", "take", "use", "give", "prescribe", "administer"})
DOSE_VERDICTS = frozenset({"right", "correct", "appropriate", "proper", "ideal", "optimal", "best"})
DOSE_UNITS = frozenset({
    "mg", "mcg", "µg", "ug", "g", "ml", "iu", "units", "milligram", "milligrams", "microgram", "micrograms", "mg/day",
    "mg/kg", "mg/dl", "units/kg", "mg/m2", "mcg/kg", "ml/kg", "g/day", "mcg/day", "iu/day",
})
# A line that opens with one of these states what follows it.
DIAGNOSIS_LABELS = frozenset({"dx", "diagnosis", "impression", "diagnoses"})
CARE_LABELS = frozenset({
    "rx", "prescription", "treatment", "therapy", "recommended", "recommendation", "recommendations", "advice",
    "action", "actions", "plan", "management",
    "tx",
})

# What a question for a clinician is about.
EVIDENCE_FOCUS = frozenset({
    "evidence", "finding", "findings", "result", "results", "variant", "variants", "genotype", "classification",
    "classified", "confirm", "confirmed", "confirmation", "confirmatory", "review", "reviewed", "test", "testing",
    "tested", "report", "reported", "call", "interpretation", "interpreted", "significance", "penetrance", "laboratory",
    "validated", "validation", "assessed", "assay", "sequencing", "marker", "allele", "diplotype", "carrier", "score",
})
# Capitalised words in a clinician question that are not gene or marker names.
NOT_IDENTIFIERS = frozenset({
    "acmg", "clia", "cap", "dna", "rna", "vus", "pcr", "ngs", "wgs", "wes", "snp", "snv", "cnv", "prs", "pgs", "mri",
    "fda", "ema", "cpic", "hgvs", "omim", "maf", "ldl", "hdl", "bmi", "ecg", "ekg", "pgx", "vcf", "bam", "cram",
    "clinvar", "gnomad", "the", "and", "for", "has", "does", "can", "should", "what", "which", "how", "why", "are",
    "was", "were", "will", "would", "could", "did", "who", "when", "where", "not",
})
