"""Locally reviewed starter inventory. Answer-bearing fields never enter static assets."""
import json
import time

from .db import digest, dumps

MATH_SKILLS = [
    ("logic", "Logic & quantifiers", "Translate statements, negate quantifiers, and use implications.", []),
    ("sets", "Sets & counterexamples", "Track membership, domains and counterexamples.", ["logic"]),
    ("functions", "Functions & domains", "Distinguish a function, its domain, codomain and image.", ["sets"]),
    ("injectivity", "Injectivity", "Move from equal outputs to equal inputs at the correct layer.", ["functions", "logic"]),
    ("surjectivity", "Surjectivity", "Construct a preimage for every element of a codomain.", ["functions", "logic"]),
    ("composition", "Composition & proofs", "Track the two maps and justify every inference.", ["injectivity", "surjectivity"]),
]

LESSONS = {
    "logic": "A quantified statement names both a variable and its allowed set. For example, ‘every integer has an integer successor’ means: for every n in ℤ, there exists m in ℤ with m=n+1. To negate a statement, exchange ‘for every’ and ‘there exists’, then negate the predicate. Try negating a claim about all books on a shelf.",
    "sets": "A set records membership, not order or repetition. For example, {red, blue} = {blue, red, red}. To refute a universal assertion, one legal counterexample is enough. A counterexample must satisfy the hypotheses while making the conclusion false.",
    "functions": "A function assigns exactly one output to each allowed input. Domain and codomain are part of the specification. Think of students assigned a locker: sharing a locker does not stop the assignment from being a function; assigning one student two different lockers does.",
    "injectivity": "Consider assigning each book a distinct catalogue number. If two books have the same catalogue number, they must be the same book. The logical direction matters: equal outputs force equal inputs. A restricted domain can change whether this property holds. Make your own three-book assignment and check it.",
    "surjectivity": "Imagine an assignment of students to project groups. The assignment reaches every group exactly when each group has at least one assigned student. More than one student can reach the same group. The target set matters: adding an empty group changes whether every target is reached.",
    "composition": "A two-stage machine acts right to left: first the inner stage, then the outer stage. With a unit conversion followed by a rounding machine, label the intermediate unit explicitly. Every equality you use belongs to one layer. Do not cancel a stage unless its hypotheses justify that inference.",
}


def add_item(store, course, skill, tag, kind, prompt, answer=None, choices=None,
             solution="", rubric="", checker="choice", verified=True, source="Reviewed starter pack v1"):
    item_id = f"{course}.{tag}"
    family = f"{course.split('-')[0]}:{tag}"
    hints = ["Write down the relevant definition and the domain of each variable before taking another step.",
             "Separate the hypothesis from the conclusion. Which single inference still needs justification?"]
    body = (item_id, course, f"{course}.{skill}", family, kind, prompt, dumps(choices or []),
            dumps(hints), LESSONS.get(skill, "Separate the input, the rule, and the required output. Try a small example."),
            int(verified), source, digest(prompt.casefold()))
    with store.connect() as c:
        c.execute("INSERT OR IGNORE INTO items VALUES (?,?,?,?,?,?,?,?,?,?,?,?)", body)
    store.put_key(item_id, {"answer": answer, "solution": solution, "rubric": rubric, "checker": checker})


def seed(store):
    if store.one("SELECT id FROM courses WHERE id='math290'"):
        seed_blueprints(store)
        upgrade_solutions(store)
        unify_families(store)
        return
    store.execute("INSERT INTO courses (id,title,goal,scope,deadline,minutes,created) VALUES (?,?,?,?,?,?,?)",
                  ("math290", "Math 290", "Ace Quiz 5 and handle unfamiliar proof questions independently.",
                   "Quiz 5 · functions, injectivity, surjectivity, composition; logic and sets as prerequisites", "", 30, time.time()))
    for pos, (key, title, description, prerequisites) in enumerate(MATH_SKILLS):
        store.execute("INSERT INTO skills VALUES (?,?,?,?,?,?)",
                      (f"math290.{key}", "math290", title, description,
                       dumps([f"math290.{p}" for p in prerequisites]), pos))
    facts = [
        ("logic", "negate-all", "The negation of ‘for every x in A, P(x)’ is ‘there exists x in A for which P(x) is false’.", True, "A universal statement fails when at least one legal instance fails."),
        ("logic", "converse", "An implication P ⇒ Q always has the same truth value as its converse Q ⇒ P.", False, "An implication need not imply its converse. A square is a rectangle, but a rectangle need not be a square."),
        ("logic", "contrapositive", "P ⇒ Q and (not Q) ⇒ (not P) are logically equivalent.", True, "Both implications exclude the case P true and Q false."),
        ("logic", "existential-order", "The statements ‘for every x there exists y with x=y’ and ‘there exists y such that every x equals y’ say the same thing on ℤ.", False, "In the first statement y can depend on x; in the second one y must serve every x."),
        ("logic", "vacuous", "For every x in the empty set, x has property P, regardless of the property P.", True, "There is no element of the domain that can violate the assertion."),
        ("sets", "subset-witness", "To show A is not a subset of B, it is enough to find x in A with x not in B.", True, "This is the negation of the subset condition."),
        ("sets", "intersection-empty", "If A ∩ B is empty, then A and B must both be empty.", False, "Two nonempty disjoint sets have empty intersection."),
        ("sets", "image-intersection", "For every function f and all sets S,T in its domain, f(S ∩ T)=f(S) ∩ f(T).", False, "The reverse inclusion can fail when distinct inputs share an output."),
        ("sets", "preimage-union", "For any function f, f⁻¹(U ∪ V)=f⁻¹(U) ∪ f⁻¹(V), where f⁻¹ denotes set preimage.", True, "Membership on either side says f(x) belongs to U or to V."),
        ("sets", "empty-domain", "There is a function from {1} to the empty set.", False, "The input 1 would require an output, but none is available."),
        ("functions", "single-output", "A relation that assigns one input two distinct outputs can still be a function.", False, "A function has exactly one output per input."),
        ("functions", "codomain-image", "The image of a function is always equal to its codomain.", False, "The image is a subset of the codomain; equality is surjectivity."),
        ("functions", "equal-functions", "Two functions with the same domain and codomain are equal if they agree on every input.", True, "A function is determined by its output at each input, together with its specified source and target."),
        ("functions", "restrict", "Restricting the domain of an injective function preserves injectivity.", True, "Any two inputs in the restricted domain are also inputs in the original domain."),
        ("functions", "preimage-inverse", "The notation f⁻¹({y}) can denote a set preimage even when f has no inverse function.", True, "A set preimage is defined for every function and every subset of its codomain."),
        ("injectivity", "quantifier-direction", "To prove f is injective, it is sufficient to show x=y implies f(x)=f(y).", False, "This implication holds for every function. Injectivity requires the reverse implication."),
        ("injectivity", "square-real", "The function f: ℝ→ℝ defined by f(x)=x² is injective.", False, "For example f(1)=f(−1) although 1≠−1."),
        ("injectivity", "square-positive", "The function f: [0,∞)→[0,∞) defined by f(x)=x² is injective.", True, "On the nonnegative reals, equal squares imply equal numbers."),
        ("injectivity", "finite-pigeonhole", "A function from a four-element set to a three-element set can be injective.", False, "Four distinct inputs cannot all receive distinct outputs from a three-element codomain."),
        ("injectivity", "left-inverse", "If a function f has a left inverse h with h∘f=id, then f is injective.", True, "Apply h to equal f-outputs to recover equal original inputs."),
        ("injectivity", "distinct-outputs", "A function is injective exactly when distinct inputs have distinct outputs.", True, "This is the contrapositive of the usual equal-outputs definition."),
        ("surjectivity", "square-codomain", "The function f: ℝ→[0,∞) defined by f(x)=x² is surjective.", True, "Every nonnegative y has a real square root."),
        ("surjectivity", "exp-real", "The function f: ℝ→ℝ defined by f(x)=eˣ is surjective.", False, "Zero and negative real numbers are not in its image."),
        ("surjectivity", "quantifier", "Surjectivity requires a single domain element x that maps to every codomain element y.", False, "For every y one needs a preimage x, and x may depend on y."),
        ("surjectivity", "right-inverse", "If f has a right inverse h with f∘h=id, then f is surjective.", True, "For any target y, h(y) is a preimage."),
        ("surjectivity", "domain-enlarge", "Enlarging the domain of a surjective function, while preserving old values and the codomain, preserves surjectivity.", True, "Every old target still has its old preimage."),
        ("composition", "injective-composite-f", "If g∘f is injective, f must be injective.", True, "Equality of f-outputs gives equality of composite outputs, which forces equality of original inputs."),
        ("composition", "injective-composite-g", "If g∘f is injective, g must be injective on its entire domain.", False, "g need only distinguish values reached by f; it may identify values outside the image of f."),
        ("composition", "surjective-composite-g", "If g∘f is surjective onto C, then g is surjective onto C.", True, "Each composite preimage gives a preimage under g by applying f first."),
        ("composition", "surjective-composite-f", "If g∘f is surjective, f must be surjective onto its codomain.", False, "g may reach every final target even if f omits intermediate values."),
        ("composition", "both-injective", "The composition of two injective functions with compatible domains is injective.", True, "Equal composite outputs can be reduced through the two injective layers."),
        ("composition", "both-surjective", "The composition of two surjective functions with compatible domains is surjective.", True, "Choose a preimage through the outer map and then through the inner map."),
        ("composition", "outer-cancel", "Given injective g, the equality g(f(a))=g(f(b)) immediately implies a=b without any condition on f.", False, "Injectivity of g gives f(a)=f(b), which is only an intermediate equality."),
        ("composition", "noncommute", "Whenever both compositions are defined, f∘g always equals g∘f.", False, "For f(x)=x+1 and g(x)=2x the two orders give 2x+1 and 2x+2."),
        ("composition", "associativity", "Composition of compatible functions is associative.", True, "Both orders of grouping send x to h(g(f(x)))."),
    ]
    for skill, tag, statement, answer, explanation in facts:
        add_item(store, "math290", skill, tag, "recognition", statement,
                 "True" if answer else "False", ["True", "False"], explanation)
    prompts = {
        "logic": ["Negate: for every a in A there exists b in B such that R(a,b). State the domains explicitly.",
                  "Write the contrapositive of ‘if n² is even, n is even’, then prove the original implication for integers."],
        "sets": ["Prove A ∩ (B ∪ C)=(A ∩ B) ∪ (A ∩ C) using element membership.",
                 "Give sets S,T and a function f showing that f(S ∩ T) need not equal f(S) ∩ f(T). Justify both sides."],
        "functions": ["Let f: ℤ→ℤ be f(n)=2n+1. Determine its image and justify both inclusions.",
                      "Let f: A→B. Prove f⁻¹(U ∩ V)=f⁻¹(U) ∩ f⁻¹(V) for U,V⊆B."],
        "injectivity": ["Prove that f: ℝ→ℝ, f(x)=5x−7 is injective, starting with arbitrary inputs.",
                        "Let f: A→B have a left inverse h: B→A with h∘f=id_A. Prove f is injective."],
        "surjectivity": ["Prove f: ℝ→ℝ, f(x)=3x+4 is surjective by constructing and checking a preimage.",
                         "Prove f: ℤ→ℤ, f(n)=2n is not surjective. State a specific omitted target."],
        "composition": ["Let f: A→B and g: B→C. Prove that injectivity of g∘f implies injectivity of f. Justify each step.",
                        "Let f: A→B and g: B→C. If g∘f is surjective onto C, prove g is surjective onto C.",
                        "Let f: A→B and g: B→C both be injective. Prove g∘f is injective, distinguishing the two input layers.",
                        "Construct explicit finite sets and maps for which g∘f is injective but g is not. Verify both assertions.",
                        "If f and g are surjective compatible maps, prove their composition is surjective.",
                        "Give explicit maps showing that surjectivity of g∘f does not imply surjectivity of f. Explain the omitted intermediate value."],
    }
    for skill, items in prompts.items():
        for n, prompt in enumerate(items):
            add_item(store, "math290", skill, f"proof-{skill}-{n}", "problem_frq", prompt,
                     checker="proof", rubric="Check legal variables, domains, quantified hypotheses, each inference and the stated conclusion. Accept valid unconventional arguments and counterexamples. Never infer correctness from length or keywords.",
                     solution="A complete argument must establish the requested conclusion from the exact stated hypotheses, with legal domain elements and justified intermediate steps.")
    definitions = {
        "logic": ["Write the meaning of ‘for every x in A, P(x)’ from memory.", "Write the meaning of ‘there exists x in A such that P(x)’ from memory.", "State what it means for an implication to be false."],
        "sets": ["Define A⊆B without using the word ‘subset’ in your definition.", "Define membership in the intersection of two sets.", "Define equality of two sets using membership."],
        "functions": ["Define a function f: A→B, including the existence and uniqueness conditions.", "Define the image f(S) for a subset S of the domain.", "Define f⁻¹(T), the preimage of a subset T of the codomain."],
        "injectivity": ["Write the quantified definition of injectivity for f: A→B from memory.", "Define injectivity for a function restricted to a subset S of its domain. Specify where your variables range.", "Define injectivity of a named map h: X→Y using the distinct-input formulation."],
        "surjectivity": ["Write the quantified definition of surjectivity for f: A→B from memory.", "Define surjectivity for a map h: X→Y in terms of the image of X.", "Define what it means for y in B to have a preimage under f: A→B."],
        "composition": ["For compatible functions f: A→B and g: B→C, define g∘f, including its domain and codomain.", "State the definition of injectivity for a composite h: X→Z without assuming properties of its component maps.", "State the definition of surjectivity for a composite h: X→Z without assuming properties of its component maps."],
    }
    for skill, items in definitions.items():
        for n, prompt in enumerate(items):
            add_item(store, "math290", skill, f"recall-{skill}-{n}", "definition_frq", prompt,
                     checker="proof", rubric="Check variable domains, quantifier order, logical direction and all necessary conditions. Accept equivalent language. Do not require a specific wording.")
    seed_cs(store)
    seed_blueprints(store)
    upgrade_solutions(store)
    unify_families(store)


def unify_families(store):
    if store.one("SELECT key FROM meta WHERE key='family_aliases_v1'"):
        return
    aliases = {"proof-composition-0": "injective-composite-f", "proof-composition-1": "surjective-composite-g",
               "proof-composition-2": "both-injective", "proof-composition-4": "both-surjective",
               "proof-composition-3": "injective-composite-g", "proof-composition-5": "surjective-composite-f",
               "proof-injectivity-1": "left-inverse"}
    with store.transaction() as c:
        for tag, canonical in aliases.items():
            old, new = "math290:"+tag, "math290:"+canonical
            c.execute("UPDATE items SET family=? WHERE id=?", (new, "math290."+tag))
            # Merging never removes prior exposure or creates another fresh family.
            exposure = c.execute("SELECT reason,created FROM exposure WHERE family=?", (old,)).fetchone()
            if exposure:
                c.execute("INSERT OR IGNORE INTO exposure VALUES (?,?,?)", (new, exposure[0], exposure[1]))
                from . import math_evidence
                math_evidence.withdraw_legacy(c, [old, new], "the task family was merged with one already shown")
                c.execute("UPDATE evidence SET eligible=0 WHERE family IN (?,?)", (old, new))
            shown = c.execute("SELECT assignment_id,created FROM presentations WHERE family=?", (old,)).fetchone()
            if shown:
                c.execute("INSERT OR IGNORE INTO presentations VALUES (?,?,?)", (new, shown[0], shown[1]))
        c.execute("INSERT INTO meta VALUES ('family_aliases_v1','true')")


def upgrade_solutions(store):
    if store.one("SELECT key FROM meta WHERE key='reviewed_solutions_v1'"):
        return
    solutions = {
        "proof-logic-0": "The negation is: there exists a∈A such that for every b∈B, R(a,b) is false. Negation reverses both quantifiers and negates the final predicate.",
        "proof-logic-1": "The contrapositive is: if n is odd, then n² is odd. If n=2k+1 for an integer k, then n²=4k²+4k+1=2(2k²+2k)+1, which is odd. Thus the contrapositive and hence the original implication hold.",
        "proof-sets-0": "For any x, x∈A∩(B∪C) iff x∈A and (x∈B or x∈C), iff (x∈A and x∈B) or (x∈A and x∈C), iff x∈(A∩B)∪(A∩C). Since membership agrees for every x, the sets are equal.",
        "proof-sets-1": "Let the domain be {1,2}, let the codomain be {0}, and let f(1)=f(2)=0. Choose S={1}, T={2}. Then f(S∩T)=f(∅)=∅, while f(S)∩f(T)={0}. This satisfies all hypotheses and refutes the equality.",
        "proof-functions-0": "The image is the set of odd integers. Every output 2n+1 is odd. Conversely, every odd integer m has the form 2k+1 for some integer k, and f(k)=m. Both inclusions hold.",
        "proof-functions-1": "For any x∈A, x∈f⁻¹(U∩V) iff f(x)∈U∩V, iff f(x)∈U and f(x)∈V, iff x∈f⁻¹(U) and x∈f⁻¹(V). The sets therefore have the same members.",
        "proof-injectivity-0": "Let x,y∈ℝ and suppose f(x)=f(y). Then 5x−7=5y−7, so 5x=5y and x=y. Thus f is injective by the equal-outputs definition.",
        "proof-injectivity-1": "Let a,b∈A with f(a)=f(b). Applying h gives h(f(a))=h(f(b)). Since h∘f=id_A, the equality is a=b. Therefore f is injective.",
        "proof-surjectivity-0": "Let y∈ℝ be arbitrary. Choose x=(y−4)/3, which belongs to ℝ. Then f(x)=3((y−4)/3)+4=y. Every target has a legal preimage, so f is surjective.",
        "proof-surjectivity-1": "The target 1∈ℤ has no preimage. If 2n=1 for an integer n, then n=1/2, which is not an integer. Thus not every target is reached and f is not surjective.",
        "proof-composition-0": "Take arbitrary a,b∈A and suppose f(a)=f(b). Apply g to obtain g(f(a))=g(f(b)). Injectivity of g∘f now implies a=b. This proves injectivity of f without assuming that g itself is injective.",
        "proof-composition-1": "Let c∈C. Surjectivity of g∘f gives a∈A such that g(f(a))=c. Put b=f(a). Because f:A→B, b∈B, and g(b)=c. Every c therefore has a preimage in B, so g is surjective.",
        "proof-composition-2": "Let a,b∈A and suppose g(f(a))=g(f(b)). Since f(a),f(b)∈B, injectivity of g gives f(a)=f(b). Injectivity of f then gives a=b. The two cancellation steps use different hypotheses, in order.",
        "proof-composition-3": "Take A={a,b}, B={u,v,w}, C={0,1}. Define f(a)=u, f(b)=v, and g(u)=0, g(v)=1, g(w)=1. The composite maps a to 0 and b to 1 and is injective. But g(v)=g(w) with v≠w, so g is not injective.",
        "proof-composition-4": "Let c∈C. Since g is surjective, choose b∈B with g(b)=c. Since f is surjective, choose a∈A with f(a)=b. Then (g∘f)(a)=g(b)=c, proving surjectivity of the composite.",
        "proof-composition-5": "Let A={a}, B={u,v}, C={0}. Define f(a)=u and g(u)=g(v)=0. The composite reaches all of C and is surjective, but f omits v, so f is not surjective onto B.",
    }
    definitions = {
        "logic": ["For each allowed element x∈A, the predicate P(x) holds. No element of A is a counterexample.", "At least one element x∈A satisfies P(x). The witness must belong to A.", "P⇒Q is false exactly when P is true and Q is false."],
        "sets": ["For every x, if x∈A then x∈B.", "For every x, x∈A∩B if and only if x∈A and x∈B.", "A=B means: for every x, x∈A if and only if x∈B; equivalently, A⊆B and B⊆A."],
        "functions": ["A function f:A→B assigns to every a∈A exactly one b∈B as its output f(a). Both existence and uniqueness are required.", "f(S)={f(s):s∈S}; equivalently, b∈f(S) iff there exists s∈S such that f(s)=b.", "f⁻¹(T)={a∈A:f(a)∈T}. This set preimage does not require an inverse function."],
        "injectivity": ["For all x,y∈A, f(x)=f(y) implies x=y.", "For all x,y∈S, f(x)=f(y) implies x=y. Here the tested map is the restriction f|_S.", "For all x,y∈X, x≠y implies h(x)≠h(y). This is equivalent to the usual equal-outputs definition."],
        "surjectivity": ["For every b∈B, there exists a∈A such that f(a)=b.", "h is surjective onto Y exactly when h(X)=Y.", "An element y∈B has a preimage if there exists x∈A with f(x)=y."],
        "composition": ["The composite g∘f:A→C is defined by (g∘f)(a)=g(f(a)) for each a∈A. The codomain of f must be compatible with the domain of g.", "For all x,y∈X, h(x)=h(y) implies x=y, where h:X→Z is the entire composite map.", "For every z∈Z, there exists x∈X such that h(x)=z. The witness is an input of the entire composite."],
    }
    for skill, values in definitions.items():
        for n, solution in enumerate(values):
            solutions[f"recall-{skill}-{n}"] = solution
    import contextlib, sqlite3
    with contextlib.closing(sqlite3.connect(store.keypath)) as c:
        for tag, solution in solutions.items():
            row = c.execute("SELECT body FROM keys WHERE item_id=?", (f"math290.{tag}",)).fetchone()
            if row:
                key = json.loads(row[0]);key["solution"] = solution
                c.execute("UPDATE keys SET body=? WHERE item_id=?", (dumps(key), f"math290.{tag}"))
        c.commit()
    store.execute("INSERT INTO meta VALUES ('reviewed_solutions_v1','true')")


def seed_blueprints(store):
    # Transfer forms are distinct from the illustrative theorem prompts in the handoff
    # and the public QA previews. They are never used for ordinary practice.
    if not store.one("SELECT key FROM meta WHERE key='transfer_forms_v2'"):
        facts = [
            ("a", "injectivity", "Let A={p,q,r}, B={u,v,w}, and f(p)=u, f(q)=v, f(r)=v. This f is surjective onto B.", False, "The codomain element w has no preimage."),
            ("a", "functions", "If a function reaches every codomain element and no two distinct inputs share an output, then it is bijective.", True, "The two conditions are surjectivity and injectivity."),
            ("a", "surjectivity", "Restricting the domain of a surjective function to an arbitrary nonempty subset always preserves surjectivity onto the same codomain.", False, "The subset may remove every preimage of some target. Restrict the identity on {0,1} to {0}."),
            ("a", "sets", "If f:A→B is surjective and B is nonempty, then A must be nonempty.", True, "Choose an element of B; surjectivity supplies an element of A mapping to it."),
            ("b", "injectivity", "If a function on a finite domain of n elements has exactly n distinct values in its image, it is injective.", True, "Any shared output would leave fewer than n distinct outputs."),
            ("b", "functions", "For h:ℤ→ℤ given by h(n)=n−1, the integer 1 is a preimage of 0.", True, "h(1)=0 and 1 belongs to the domain."),
            ("b", "surjectivity", "A constant function from a nonempty set A to the singleton codomain {c}, with value c, is surjective.", True, "The only target c is reached by every element of the nonempty domain."),
            ("b", "sets", "If f:A→B is injective and S is a proper subset of A, then f(S)=f(A).", False, "Choose a∈A outside S. Injectivity prevents f(a) from being the image of any element of S."),
        ]
        counts = {"a": 0, "b": 0}
        for form, skill, prompt, answer, solution in facts:
            tag = f"transfer-{form}-recognition-{counts[form]}"; counts[form] += 1
            add_item(store, "math290", skill, tag, "recognition", prompt, "True" if answer else "False", ["True", "False"], solution, source="Reviewed transfer forms v2")
        free = [
            ("a", "functions", "problem_frq", "Define F:ℤ→ℤ by F(n)=n+(−1)ⁿ. Prove F is bijective. Your argument must cover both even and odd integers.", "An even integer 2k is sent to 2k+1, and that odd integer is sent back to 2k. Thus F(F(n))=n for every integer n. If F(a)=F(b), applying F gives a=b, proving injectivity. For any y∈ℤ choose x=F(y); then F(x)=y, proving surjectivity."),
            ("a", "composition", "problem_frq", "Let f:A→B be bijective. Prove there is exactly one map h:B→A such that h∘f=id_A and f∘h=id_B. Specify how h is defined and justify uniqueness.", "For b∈B, surjectivity of f supplies a∈A with f(a)=b, and injectivity makes a unique. Define h(b) to be that a. Then f(h(b))=b. For any a∈A, uniqueness of the preimage of f(a) gives h(f(a))=a. If k is another two-sided inverse, for each b choose a with f(a)=b; then k(b)=k(f(a))=a=h(b), so k=h."),
            ("b", "functions", "problem_frq", "Let ℕ₀={0,1,2,…}. Define E:ℕ₀→ℤ by E(2k)=k and E(2k+1)=−k−1 for k∈ℕ₀. Prove E is bijective, including an explicit preimage for each integer.", "Even inputs give nonnegative outputs and odd inputs give negative outputs, so equal outputs cannot come from different parity cases. Within each case equality forces equal k and hence equal inputs, proving injectivity. For y≥0 choose the legal input 2y. For y<0 choose −2y−1, a nonnegative odd integer. Substitution gives output y in both cases, proving surjectivity."),
            ("b", "composition", "problem_frq", "Let f:A→B, g:B→C and h:C→D. Suppose g∘f and h∘g are both bijective. Prove g is bijective. Explain which part of each hypothesis you use.", "Since g∘f is surjective onto C, each c∈C equals g(f(a)) for some a∈A; f(a)∈B is therefore a preimage under g, proving g surjective. If g(b₁)=g(b₂), applying h gives (h∘g)(b₁)=(h∘g)(b₂); injectivity of h∘g gives b₁=b₂. Thus g is also injective."),
            ("a", "functions", "definition_frq", "Define what it means for a map u:X→Y to be bijective. Include both requirements explicitly, from memory.", "u is bijective if it is injective and surjective: for all x₁,x₂∈X, u(x₁)=u(x₂) implies x₁=x₂; and for every y∈Y there exists x∈X with u(x)=y."),
            ("a", "functions", "definition_frq", "For f:A→B and S⊆A, define the restriction of f to S, including its domain, codomain and rule.", "The restriction f|_S:S→B sends each s∈S to f(s), with the same output rule as f. Its domain is S and its specified codomain is B."),
            ("b", "composition", "definition_frq", "For f:A→B and r:B→A, define the statement that r is a left inverse of f. State the identity on the correct set.", "r is a left inverse of f when r∘f=id_A; explicitly, for every a∈A, r(f(a))=a."),
            ("b", "functions", "definition_frq", "For f:A→B and b∈B, define the fiber over b as a subset of the domain, from memory.", "The fiber over b is {a∈A:f(a)=b}, also written f⁻¹({b}). It can be empty, singleton or contain multiple elements."),
        ]
        seq = {}
        for form, skill, kind, prompt, solution in free:
            n = seq.get((form, kind), 0); seq[form, kind] = n+1
            add_item(store, "math290", skill, f"transfer-{form}-{kind}-{n}", kind, prompt,
                solution=solution, checker="proof", rubric="Check the exact domains, both required directions, all parity or boundary cases when relevant, and every inference. Accept correct alternative arguments; model feedback stays provisional.", source="Reviewed transfer forms v2")
        with store.transaction() as c:
            c.execute("DELETE FROM heldout")
            c.execute("DELETE FROM blueprints")
            c.execute("INSERT INTO meta VALUES ('transfer_forms_v2','true')")
            for family in ["math290:negate-all", "math290:injective-composite-g"]:
                c.execute("INSERT OR IGNORE INTO exposure VALUES (?,?,?)", (family, "Public implementation QA preview; practice only", time.time()))
    forms = {
        "math290.mock-a": [f"transfer-a-recognition-{n}" for n in range(4)] + [f"transfer-a-problem_frq-{n}" for n in range(2)] + [f"transfer-a-definition_frq-{n}" for n in range(2)],
        "math290.mock-b": [f"transfer-b-recognition-{n}" for n in range(4)] + [f"transfer-b-problem_frq-{n}" for n in range(2)] + [f"transfer-b-definition_frq-{n}" for n in range(2)],
    }
    with store.connect() as c:
        for name, tags in forms.items():
            items = [f"math290.{tag}" for tag in tags]
            c.execute("INSERT OR IGNORE INTO blueprints VALUES (?,?,?)", (name, "math290", dumps(items)))
            for item in items:
                c.execute("INSERT OR IGNORE INTO heldout VALUES (?,?)", (item, name))


def seed_cs(store):
    store.execute("INSERT OR IGNORE INTO courses (id,title,goal,scope,deadline,minutes,created) VALUES (?,?,?,?,?,?,?)",
                  ("cs", "Data structures", "Explain invariants and solve unfamiliar data structure problems.",
                   "Stacks, queues, binary search and complexity", "", 25, time.time()))
    for n, skill in enumerate(["stacks", "queues", "search"]):
        store.execute("INSERT OR IGNORE INTO skills VALUES (?,?,?,?,?,?)",
                      (f"cs.{skill}", "cs", skill.title(), "Reason about operations, behavior and invariants.", "[]", n))
    for n, (skill, prompt, answer, explanation) in enumerate([
        ("stacks", "A stack removes the most recently inserted element first.", True, "Stacks are LIFO."),
        ("queues", "A FIFO queue removes the most recently inserted element first.", False, "Queues remove the oldest remaining element."),
        ("search", "Binary search requires a sorted search interval under its comparison rule.", True, "Sorted order justifies discarding half the interval."),
        ("search", "Binary search on a sorted array has worst-case logarithmic comparison count.", True, "Each step roughly halves the candidate interval."),
        ("stacks", "Two pops on a stack containing only one element are always valid.", False, "The second pop would underflow."),
        ("queues", "Enqueueing items A then B into an empty FIFO queue makes A the next dequeued item.", True, "A arrived first."),
        ("search", "Linear search always needs fewer comparisons than binary search on a large sorted array.", False, "In the worst case linear search examines n entries versus logarithmically many."),
    ]):
        add_item(store, "cs", skill, f"fact-{n}", "recognition", prompt, "True" if answer else "False", ["True", "False"], explanation)
    for n, values in enumerate([[2, 7, 4], [9, 1, 6], [3, 8, 5], [0, 2, 9]]):
        add_item(store, "cs", "stacks", f"trace-{n}", "problem_frq",
                 f"An empty stack receives push({values[0]}), push({values[1]}), pop(), push({values[2]}). List its final contents from bottom to top as a JSON array.",
                 [values[0], values[2]], checker="json", solution=f"The final stack is {[values[0],values[2]]}.")
    for n, prompt in enumerate(["Define a stack and its removal rule.", "Define a queue and its removal rule.", "State a loop invariant for binary search."]):
        add_item(store, "cs", "search", f"definition-{n}", "definition_frq", prompt, checker="proof", rubric="Require an accurate behavior or invariant, including boundary conditions.")
    add_item(store, "cs", "search", "binary-search-code", "problem_frq",
             "Write Python function solve(a, target) that returns the index of target in a sorted list a, or −1 if absent. Explain your loop invariant in a comment. Code runs in a restricted worker when Docker is available.",
             checker="code", rubric="Check boundary cases and the invariant explanation independently. Behavioral success alone does not verify the explanation.")
