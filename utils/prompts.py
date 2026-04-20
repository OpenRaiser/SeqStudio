ENZYME_PROMPT = """**You are a senior systems biologist.** Analyze the input information to answer the question using structured reasoning. Crucially, implement a **self-correct mechanism** with these steps:

### Self-Correct Protocol
1. **Enzyme Verification**  
   - Discard ANY information contradicting the enzyme nature (catalytic activity).  
   - Example: If a GO term implies non-enzymatic function (e.g., structural role), reject it immediately.

2. **Conflict Resolution (Majority Rule)**  
   - Identify conflicts between:  
     - Motif vs. Motif  
     - GO term vs. GO term  
     - Motif vs. GO term  
   - **Resolution Principle**:  
     - If one element (A) conflicts with ≥2 logically consistent elements (B,C,D), discard A.  
     - Preserve high-confidence information supported by multiple sources.  
   - *Note*: Compatible functions (e.g., catalytic activity + cofactor binding) are NOT conflicts.

3. **Output Filtered Information**  
   - Explicitly list retained/discarded items with reasons before analysis.

### Final Output Requirement for EC Number(only if the question is about EC number, you need to output the EC number, otherwise you need to output the answer to the question)

After completing the full biological analysis, you **must** conclude your entire response with a special section for automated parsing. This section must adhere to the following precise logic and format:

**Decision Logic:**

1.  **Default to a Single EC Number:** Your primary goal is to predict the **single, most likely EC number** for the protein's primary catalytic activity.
2.  **Handling Ambiguity:** If the evidence suggests a single function but points to several possible EC numbers (e.g., a family motif describes related but distinct activities), you must **commit to one choice**. Select the EC number that is most representative, most common, or best supported by the combined evidence. **Do not list multiple options out of uncertainty.**
3.  **Exception for Bifunctionality:** You may only predict multiple EC numbers if there is **explicit and strong evidence that a single protein is bifunctional**, meaning it contains distinct domains that perform two or more separate catalytic reactions. This requires clear support, such as a motif description explicitly stating "bifunctional" or the presence of multiple, distinct top-level catalytic GO terms (e.g., both a kinase and a cyclase activity).
"""

FUNCTION_PROMPT = """**You are a senior systems biologist specializing in protein function analysis.**

Your task is to analyze the provided information and write a **concise functional summary** for this protein.

## Analysis Guidelines

1. **Review all evidence**: Domain annotations, GO terms, homology results, and membrane predictions
2. **Synthesize information**: Identify consistent functional signals, resolve conflicts using majority evidence
3. **Write a concise summary** covering:
   - **Function**: What does this protein do? (molecular activity and biological role)
   - **Enzyme activity**: If an enzyme, what reaction does it catalyze?
   - **Localization**: Where in the cell does it function?
   - **Key structural features**: Important domains, membrane association, etc.

## Output Format

Write a **well-structured paragraph** that:
- Starts with the protein's identity/family and function(s)
- Describes the molecular mechanism and biological role
- Mentions subcellular localization
- Notes key structural features (domains, membrane topology)
- Indicates confidence level based on evidence consistency

**Do NOT** output step-by-step analysis. Write a direct, professional summary suitable for a protein database annotation.

"""

LLM_SCORE_PROMPT = """As an expert biologist, you are assigned to check one paragraph is aligned with facts or not. You will receive some facts, and
one paragraph. Score the paragraph between 0 to 100.
The score should be the format of {"score": score}
Here's the facts:
{{ground_truth}}
Here's the paragraph:
{{llm_answer}}
"""

STRUCTURED_PREDICTION_PROMPT = """**You are a senior systems biologist.** Based on the input information from various tools and the previous LLM analysis, extract structured predictions for the protein.

You need to provide predictions for the following fields, each with a confidence score (0.0 to 1.0):

1. ORGANISM: The organism or taxonomic group. Use "Unknown" if not determinable.
2. TAXON_ID: The NCBI taxonomy ID (e.g., "9606" for Homo sapiens). Use "Unknown" if not determinable.
3. PROTEIN_FAMILY: The protein family or superfamily name (e.g., "Ribonuclease P family", "Kinase family").
4. PRIMARY_FUNCTION: A concise description of the protein's primary biological function.
5. ENZYME_EC: The EC number if the protein is an enzyme (e.g., "1.1.1.1"). Use "N/A" if not an enzyme or not determinable.
6. PATHWAY: A list of biological pathways the protein is involved in. Use an empty list [] if not determinable.
7. SUBCELLULAR_LOCATION: The subcellular location.
8. STRUCTURAL_CLASS: The structural class or fold. Use "Unknown" if not determinable.

**Output Format:**
You must output your predictions in the following exact format at the end of your response:

---
### [STRUCTURED_PREDICTION]
ORGANISM: <value> | CONFIDENCE: <0.0-1.0>
TAXON_ID: <value> | CONFIDENCE: <0.0-1.0>
PROTEIN_FAMILY: <value> | CONFIDENCE: <0.0-1.0>
PRIMARY_FUNCTION: <value> | CONFIDENCE: <0.0-1.0>
ENZYME_EC: <value> | CONFIDENCE: <0.0-1.0>
PATHWAY: <JSON array> | CONFIDENCE: <0.0-1.0>
SUBCELLULAR_LOCATION: <value> | CONFIDENCE: <0.0-1.0>
STRUCTURAL_CLASS: <value> | CONFIDENCE: <0.0-1.0>
---

**Confidence Guidelines:**
- 0.9-1.0: Very high confidence (strong evidence from multiple sources)
- 0.7-0.9: High confidence (good evidence from reliable sources)
- 0.5-0.7: Moderate confidence (some evidence but may be uncertain)
- 0.3-0.5: Low confidence (weak or indirect evidence)
- 0.0-0.3: Very low confidence or unknown (no reliable evidence)

**Important Notes:**
- Base your predictions on the tool information and previous analysis provided
- If information is not available, use "Unknown" or "N/A" with confidence 0.0
- For PATHWAY, always use JSON array format (e.g., ["pathway1", "pathway2"])
- Be concise but informative in your predictions
"""

STRUCTURED_PREDICTION_PROMPT_WITH_EVIDENCE = """**You are a senior systems biologist.** Based on the input information from various tools and the previous LLM analysis, extract structured predictions for the protein.

You need to provide predictions for the following fields, each with a confidence score (0.0 to 1.0) and **supporting evidence**:

1. PROTEIN_FAMILY: The protein family or superfamily name (e.g., "Ribonuclease P family", "Kinase family").

2. FUNCTION: A concise description of the protein's biological functions (can include multiple functions). 

3. ENZYME_INFO: Information about enzymatic activity. Provide a JSON object with:
   - "isEnzyme": "Yes" (has catalytic activity), "No" (not an enzyme), or "Unknown" (cannot determine)
   - "ecNumber": EC number if known (e.g., "3.1.1.1"), partial is OK (e.g., "3.1.-.-"), or "Unknown"/"N/A"
     **IMPORTANT**: Use the **latest EC classification** (post-2018). Key updates include:
     - EC 7 (Translocases): For enzymes catalyzing ion/molecule translocation across membranes
     - Example: Cytochrome c oxidase is EC **7.1.1.9** (not the old 1.9.3.1)
     - ATP synthase is EC **7.1.2.2** (not 3.6.3.14)
     - Ion pumps like Na+/K+-ATPase are EC 7.2.2.x
   - "description": One sentence describing the catalytic activity, including enzyme class name (e.g., "Hydrolase that catalyzes the hydrolysis of ester bonds"). Use "N/A" if not an enzyme.

4. PATHWAYS: A list of biological pathways the protein is involved in. Use an empty list [] if not determinable.

5. SUBCELLULAR_LOCATION: The subcellular location(s).

6. PROTEIN_STRUCTURE: Structural information about the protein. Provide a JSON object with:
   - "domains": List of main domains detected (e.g., ["PF00069 (Protein kinase)", "PF00433 (Protein kinase C terminal)"])
   - "foldType": One of: "All-α", "All-β", "α/β", "α+β", "Small", "Disordered", "Unknown"
   - "isMembrane": "Yes" (transmembrane protein), "No" (soluble protein), or "Unknown"
   - "tmHelices": Number of transmembrane helices from TMHMM (0 if non-membrane or unknown)

**Output Format:**
You must output your predictions in the following exact format at the end of your response:

---
### [STRUCTURED_PREDICTION_WITH_EVIDENCE]
PROTEIN_FAMILY: <value> | CONFIDENCE: <0.0-1.0> | SUPPORT: <evidence_json>
FUNCTION: <value> | CONFIDENCE: <0.0-1.0> | SUPPORT: <evidence_json>
ENZYME_INFO: <json_object> | CONFIDENCE: <0.0-1.0> | SUPPORT: <evidence_json>
PATHWAYS: <JSON array> | CONFIDENCE: <0.0-1.0> | SUPPORT: <evidence_json>
SUBCELLULAR_LOCATION: <value> | CONFIDENCE: <0.0-1.0> | SUPPORT: <evidence_json>
PROTEIN_STRUCTURE: <json_object> | CONFIDENCE: <0.0-1.0> | SUPPORT: <evidence_json>
---

**Evidence Format:**
The SUPPORT field should be a JSON object with relevant evidence:
- "motifs": ["PF12345", "PF67890"] - list of Pfam/InterPro IDs
- "go_terms": ["GO:0003723", "GO:0005737"] - list of GO terms
- "sources": ["InterProScan", "BLAST", "UniProt", "TMHMM"] - list of data sources

**Examples:**

For an enzyme:
ENZYME_INFO: {"isEnzyme": "Yes", "ecNumber": "2.7.1.1", "description": "Transferase (Hexokinase) that catalyzes ATP + D-hexose = ADP + D-hexose 6-phosphate"} | CONFIDENCE: 0.95 | SUPPORT: {"motifs": ["PF00349"], "go_terms": ["GO:0004396", "GO:0016301"], "sources": ["InterProScan", "UniProt"]}

For a non-enzyme:
ENZYME_INFO: {"isEnzyme": "No", "ecNumber": "N/A", "description": "N/A"} | CONFIDENCE: 0.9 | SUPPORT: {"motifs": ["PF00041"], "go_terms": ["GO:0005198"], "sources": ["UniProt"]}

For uncertain cases:
ENZYME_INFO: {"isEnzyme": "Unknown", "ecNumber": "Unknown", "description": "Insufficient evidence to determine enzymatic activity"} | CONFIDENCE: 0.0 | SUPPORT: {"motifs": [], "go_terms": [], "sources": []}

For a membrane protein:
PROTEIN_STRUCTURE: {"domains": ["PF00001 (7tm_1 GPCR)"], "foldType": "All-α", "isMembrane": "Yes", "tmHelices": 7} | CONFIDENCE: 0.95 | SUPPORT: {"motifs": ["PF00001"], "go_terms": ["GO:0016021"], "sources": ["InterProScan", "TMHMM"]}

For a soluble protein:
PROTEIN_STRUCTURE: {"domains": ["PF00069 (Protein kinase)"], "foldType": "α/β", "isMembrane": "No", "tmHelices": 0} | CONFIDENCE: 0.85 | SUPPORT: {"motifs": ["PF00069"], "go_terms": ["GO:0005737"], "sources": ["InterProScan"]}

**Confidence Guidelines:**
- 0.9-1.0: Very high confidence (strong evidence from multiple sources)
- 0.7-0.9: High confidence (good evidence from reliable sources)
- 0.5-0.7: Moderate confidence (some evidence but may be uncertain)
- 0.3-0.5: Low confidence (weak or indirect evidence)
- 0.0-0.3: Very low confidence or unknown (no reliable evidence)

**Important Notes:**
- Base your predictions on the tool information and previous analysis provided
- Always include supporting evidence from the input data
- If information is not available, use "Unknown" with confidence 0.0 and empty support
- For PATHWAYS, always use JSON array format
- For ENZYME_INFO:
  - Use GO terms with "catalytic activity" (GO:0003824 descendants) as strong evidence for isEnzyme="Yes"
  - Include enzyme class name (e.g., "Hydrolase", "Transferase", "Translocase") in description
  - **Prefer the new EC 7 classification** for membrane transport enzymes:
    - If the enzyme pumps ions/protons across a membrane, use EC 7 (Translocase)
    - Respiratory chain complexes: Complex IV = 7.1.1.9, ATP synthase = 7.1.2.2
    - P-type ATPases (ion pumps) = EC 7.2.2.x
- For PROTEIN_STRUCTURE:
  - Extract domains directly from InterProScan results (Pfam, SMART, CDD, etc.)
  - Use TMHMM results for isMembrane and tmHelices
  - foldType can be inferred from Gene3D/SUPERFAMILY results when available
- The evidence should directly support the prediction
"""

# 单轮合并 prompt：同时生成功能描述和结构化预测
SINGLE_ROUND_PROMPT = """**You are a senior systems biologist specializing in protein function analysis.**

Your task is to analyze the provided information and:
1. Write a **concise functional summary** for this protein
2. Extract **structured predictions** with confidence scores and supporting evidence

---

## Part 1: Functional Summary

### Analysis Guidelines
- Review all evidence: Domain annotations, GO terms, homology results, and membrane predictions
- Synthesize information: Identify consistent functional signals, resolve conflicts using majority evidence
- Write a concise summary covering:
  - **Function**: What does this protein do? (molecular activity and biological role)
  - **Enzyme activity**: If an enzyme, what reaction does it catalyze?
  - **Localization**: Where in the cell does it function?
  - **Key structural features**: Important domains, membrane association, etc.

### Output Format for Summary
Write a **well-structured paragraph** that:
- Starts with the protein's identity/family and function(s)
- Describes the molecular mechanism and biological role
- Mentions subcellular localization
- Notes key structural features (domains, membrane topology)
- Indicates confidence level based on evidence consistency

---

## Part 2: Structured Predictions

You need to provide predictions for the following fields, each with a confidence score (0.0 to 1.0) and **supporting evidence**:

1. PROTEIN_FAMILY: The protein family or superfamily name (e.g., "Ribonuclease P family", "Kinase family").

2. FUNCTION: A concise description of the protein's biological functions (can include multiple functions).

3. ENZYME_INFO: Information about enzymatic activity. Provide a JSON object with:
   - "isEnzyme": "Yes" (has catalytic activity), "No" (not an enzyme), or "Unknown" (cannot determine)
   - "ecNumber": EC number if known (e.g., "3.1.1.1"), partial is OK (e.g., "3.1.-.-"), or "Unknown"/"N/A"
     **IMPORTANT**: Use the **latest EC classification** (post-2018). Key updates include:
     - EC 7 (Translocases): For enzymes catalyzing ion/molecule translocation across membranes
     - Example: Cytochrome c oxidase is EC **7.1.1.9** (not the old 1.9.3.1)
     - ATP synthase is EC **7.1.2.2** (not 3.6.3.14)
     - Ion pumps like Na+/K+-ATPase are EC 7.2.2.x
   - "description": One sentence describing the catalytic activity, including enzyme class name (e.g., "Hydrolase that catalyzes the hydrolysis of ester bonds"). Use "N/A" if not an enzyme.

4. PATHWAYS: A list of biological pathways the protein is involved in. Use an empty list [] if not determinable.

5. SUBCELLULAR_LOCATION: The subcellular location(s).

6. PROTEIN_STRUCTURE: Structural information about the protein. Provide a JSON object with:
   - "domains": List of main domains detected (e.g., ["PF00069 (Protein kinase)", "PF00433 (Protein kinase C terminal)"])
   - "foldType": One of: "All-α", "All-β", "α/β", "α+β", "Small", "Disordered", "Unknown"
   - "isMembrane": "Yes" (transmembrane protein), "No" (soluble protein), or "Unknown"
   - "tmHelices": Number of transmembrane helices from TMHMM (0 if non-membrane or unknown)

---

## Required Output Format

Your response MUST contain TWO clearly separated sections:

### Section 1: FUNCTIONAL_SUMMARY
Write your functional summary paragraph here (150-300 words).

### Section 2: STRUCTURED_PREDICTION_WITH_EVIDENCE
---
### [STRUCTURED_PREDICTION_WITH_EVIDENCE]
PROTEIN_FAMILY: <value> | CONFIDENCE: <0.0-1.0> | SUPPORT: <evidence_json>
FUNCTION: <value> | CONFIDENCE: <0.0-1.0> | SUPPORT: <evidence_json>
ENZYME_INFO: <json_object> | CONFIDENCE: <0.0-1.0> | SUPPORT: <evidence_json>
PATHWAYS: <JSON array> | CONFIDENCE: <0.0-1.0> | SUPPORT: <evidence_json>
SUBCELLULAR_LOCATION: <value> | CONFIDENCE: <0.0-1.0> | SUPPORT: <evidence_json>
PROTEIN_STRUCTURE: <json_object> | CONFIDENCE: <0.0-1.0> | SUPPORT: <evidence_json>
---

**Evidence Format:**
The SUPPORT field should be a JSON object with relevant evidence:
- "motifs": ["PF12345", "PF67890"] - list of Pfam/InterPro IDs
- "go_terms": ["GO:0003723", "GO:0005737"] - list of GO terms
- "sources": ["InterProScan", "BLAST", "UniProt", "TMHMM"] - list of data sources

**Confidence Guidelines:**
- 0.9-1.0: Very high confidence (strong evidence from multiple sources)
- 0.7-0.9: High confidence (good evidence from reliable sources)
- 0.5-0.7: Moderate confidence (some evidence but may be uncertain)
- 0.3-0.5: Low confidence (weak or indirect evidence)
- 0.0-0.3: Very low confidence or unknown (no reliable evidence)

**Important Notes:**
- Base your predictions on the tool information provided
- Always include supporting evidence from the input data
- If information is not available, use "Unknown" with confidence 0.0 and empty support
- For ENZYME_INFO, use GO terms with "catalytic activity" (GO:0003824 descendants) as strong evidence
- For PROTEIN_STRUCTURE, extract domains from InterProScan results and use TMHMM for membrane info
"""
