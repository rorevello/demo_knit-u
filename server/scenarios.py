"""Preloaded demo scenarios (the same as in the paper and in the Gradio interface)."""

RARE_DISEASES = [
    "Williams syndrome",
    "Marfan syndrome",
    "congenital contractural arachnodactyly",
    "acute myeloid leukaemia",
]

# the 39 class labels of PREGONTO (BioPortal), used as keywords while PREGONTO is held out
PREGONTO_KEYWORDS = [
    "pregnancy indicator", "complications of later pregnancy", "current pregnancy",
    "diagnosis of gestational diabetes", "fetal observations", "issue of pregnancy claim form",
    "length of gestation", "maternity booking", "performance of antenatal examination",
    "performance of antenatal tests investigations", "pregnancy test result positive",
    "provision of antenatal care", "record of antenatal data", "record of pre-eclampsia",
    "recording of fetal position", "referral relating to current pregnancy", "threatened abortion",
    "vomiting in pregnancy", "pregnancy outcome", "non-term pregnancy", "current ectopic pregnancy",
    "occurrence of abortion", "occurrence of blighted ovum", "occurrence of intrauterine death",
    "occurrence of miscarriage", "occurrence of termination of pregnancy", "post miscarriage counselling",
    "presence of mole", "removal of products of conception", "term pregnancy",
    "delivery of potentially viable baby", "depression post partum",
    "issue of completed maternity services claim", "obstetric wound problems",
    "performance of postnatal examination", "presentation at delivery", "provision of postnatal care",
    "puerperal findings", "recording of current breast feeding",
]

# class names of RoboOntology (https://w3id.org/RoboOntology), which has no rdfs:labels
ROBOTICS = [
    "robot", "component", "requirement", "task", "environment", "inspection", "legged robot",
    "wheeled robot", "flying robot", "wheels", "battery depletion risk", "patrol success probability",
    "maintenance, repair and install", "outdoors",
]

SCENARIOS = [
    {
        "id": "rare-obo", "title": "Rare diseases", "tag": "OBO Foundry · FOO",
        "description": "Four rare-disease terms resolved against OBO Foundry. The merged hierarchy "
                       "mixes classes from MONDO, HP and other OBO ontologies with their original IRIs.",
        "keywords": RARE_DISEASES, "sources": ["obo_fundry"], "strategy": "FOO", "excluded": [],
    },
    {
        "id": "rare-all", "title": "Rare diseases, all repositories", "tag": "3 sources · SCD",
        "description": "The same terms over BioPortal, OBO Foundry and W3ID at once. Open the "
                       "Compare criteria tab to see what each criterion would select.",
        "keywords": RARE_DISEASES, "sources": ["bioportal", "obo_fundry", "w3id"], "strategy": "SCD",
        "excluded": [],
    },
    {
        "id": "pregonto", "title": "Rebuild PREGONTO (held out)", "tag": "BioPortal · FOO",
        "description": "The 39 class labels of the pregnancy ontology PREGONTO are used as keywords while "
                       "PREGONTO itself is excluded: can KNIT rebuild it from other ontologies?",
        "keywords": PREGONTO_KEYWORDS, "sources": ["bioportal"], "strategy": "FOO",
        "excluded": ["https://data.bioontology.org/ontologies/PREGONTO"],
    },
    {
        "id": "robotics", "title": "Robotics (beyond biomedicine)", "tag": "W3ID · SCO",
        "description": "Class names of RoboOntology resolved against W3ID-registered ontologies, "
                       "a repository that is not biomedical.",
        "keywords": ROBOTICS, "sources": ["w3id"], "strategy": "SCO", "excluded": [],
    },
]
