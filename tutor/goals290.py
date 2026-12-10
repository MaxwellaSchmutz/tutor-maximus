"""Exercise-grounded performance goals from Doud/Nielsen v1.04, sections 24–28.

Page numbers below are PDF pages, with printed labels ten smaller. Every exercise
24.1–28.6 was accessed while constructing this map; no chapter-29 scope is implied.
"""
import json
import re
import time

from .db import dumps

SCOPE='Doud–Nielsen §§24–28: relations, function notation, injectivity/surjectivity, composition/inverses, finite sets, pasting, characteristic functions and restrictions. Earlier sections only as prerequisites.'
CHAPTERS={24:(186,195),25:(196,205),26:(206,214),27:(215,222),28:(223,228)}
# Observable coverage requirements, separate from optional problem variations.
# A question about only one requested law cannot establish the whole compound goal.
REQUIREMENTS={
 'relation_diagrams':['Represent a finite relation with arrows or equivalent mapping data.','Identify its actual domain and image.','Determine whether it is a function using single-valuedness.'],
 'relation_domain_proofs':['Establish both inclusions for the proposed domain.','Establish both inclusions for the proposed image.'],
 'trig_domains':['Determine domain and image for a bounded trigonometric rule.','Determine domain and image for a trigonometric rule with excluded periodic inputs.'],
 'log_radical_domains':['Determine the domain and image for a logarithmic rule.','Handle both outputs and the domain/image of a signed radical relation.','Handle the denominator exclusion and image of a radical-rational rule.'],
 'identity_comparison':['Compare the ordered pairs of a finite modular power map and the identity, with a complete finite check.'],
 'representative_independence':['Express all inputs and outputs as correctly typed congruence classes.','Justify representative independence for a valid rule.','Refute representative independence for an invalid rule with equal input classes and unequal output classes.'],
 'relation_counting':['Construct a finite relation satisfying new strict domain/image size constraints.','Justify domain and image bounds by counting groups of relation pairs in a new counting problem.','Account for the single-output function case in that counting argument.'],
 'typed_function_checks':['Distinguish single-valuedness from existence on the proposed domain and membership in the proposed codomain.','Account for repeated ordered pairs as set elements.','Repair an incorrectly typed rule by changing its domain or codomain without changing the rule.'],
 'inverse_relations':['Compute the inverse by reversing ordered pairs.','Distinguish its being a function from its being a map on the entire proposed codomain, including unhit elements.'],
 'image_preimage_computation':['Compute an image of a subset.','Compute set preimages including an empty preimage.','Distinguish a set preimage from an inverse function.'],
 'image_set_operations':['Use union membership to prove a new compound image identity or inclusion.','Diagnose failure of an intersection-related image equality using a fully legal counterexample.'],
 'preimage_set_operations':['Justify union membership in a new compound preimage identity.','Justify intersection membership in that identity, with a complete proof.'],
 'function_equality':['Use domain and ordered-pair values to judge equality; differing codomains alone do not distinguish functions.','Recognize that differing domains prevent equality.','Compare modular rules using their values in the correct quotient set.'],
 'piecewise_well_defined':['Account for coverage, correctly typed component maps and compatibility of their values.','Prove that a newly specified union or pasted rule is a function, allowing an indexed family.'],
 'finite_function_enumeration':['Enumerate all maps under specified small finite-set conditions in both directions.','Classify each map for injectivity and surjectivity without demanding proofs when the exercise does not.'],
 'injectivity_proofs':['Decide injectivity with legal inputs, proving the equal-images implication or supplying a valid collision as appropriate.'],
 'surjectivity_proofs':['Decide surjectivity relative to the stated codomain with a legal arbitrary-target preimage or a verified missed target as appropriate.'],
 'modular_bijections':['Establish that the quotient-set rule is well-defined.','Establish injectivity without unjustified modular division.','Establish surjectivity onto the stated quotient set.'],
 'construct_function_properties':['Construct and justify a real map that is injective but not surjective.','Construct and justify a real map that is surjective but not injective.','Construct and justify a real bijection.','Construct and justify a real map that is neither.'],
 'rational_bijections':['Verify the rational rule has the stated domain and codomain exclusions.','Prove injectivity.','Prove surjectivity with a legal preimage.'],
 'product_domain_maps':['Treat inputs as ordered pairs and determine injectivity with a proof or collision.','Determine surjectivity with legal integer-pair witnesses or a missed codomain value.'],
 'injective_inverse_relation':['Derive the reversed-pair relation of a fresh injection and justify that it is a function on exactly its image.','Prove injectivity of that reversed-pair function.'],
 'graph_property_proofs':['Use vertical-line intersections to justify whether a new point set defines a function on the proposed domain.','Justify its injectivity or failure through horizontal-line intersections.','Justify surjectivity or failure relative to the proposed codomain.'],
 'composition_computation':['Compute compositions in the correct order.','Check that the intermediate values are in the next function domain.'],
 'composition_implications':['Justify the injectivity of a composite in a new derived problem using the properties of its factors.','Resolve outer-map surjectivity from the composite in that new setting, with legal witnesses.'],
 'identity_associativity':['Justify the use of identity compositions in a new derived equality.','Justify reassociation with legal domains and pointwise values or established definitions.'],
 'composition_counterexamples':['Construct and verify new constrained maps showing the outer map alone does not settle composite surjectivity.','Construct and verify a new constrained example with an injective composite and a noninjective outer map.'],
 'two_sided_inverse':['Use both inverse identity compositions correctly to establish a resulting map or bijection in a fresh problem.','Justify the derived inverse or uniqueness claim using both identities.'],
 'inverse_composition':['Give correctly ordered inverse factors with valid domains in a new composite or function equation.','Justify the claimed map or inverse equality using the inverse identities.'],
 'inverse_formula':['Establish bijectivity of the given rational map.','Derive its inverse rule with the correct domain and codomain.','Verify the inverse claim.'],
 'finite_iterates':['Compute the inverse of a finite permutation.','Compute its second and third iterates.','Determine its general nth iterate from its cycles.'],
 'finite_image_bounds':['Derive a new finite image/cardinality consequence using justified counting.','Connect surjectivity with image cardinality in the new finite setting.','Account for finiteness and size hypotheses when justifying injective or surjective equality cases.'],
 'pasting_bijections':['Establish legal component bijections on matching partitions or an equally complete direct verification.','Establish the whole map is bijective, including cross-part behavior.','Handle a concrete integer/product-set construction of the section exercise type.'],
 'restrictions':['Construct image-preserving injective restrictions of a fresh finite rule.','Justify which subsets yield injective restrictions using arbitrary legal inputs.','Prove their bijectivity onto the preserved image.'],
 'characteristic_identities':['Prove or correctly apply characteristic-function behavior on disjoint unions.','Prove or correctly apply the multiplicative intersection identity.','Prove or correctly apply the overlap correction for a general union.'],
}
# slug, section, target, base skill, relevant pages, exercise refs, prerequisites, variations
GOALS=[
('relation_diagrams',24,'Read and draw a finite relation; identify its domain, image and whether it is a function','functions',[186,187,193,194],['24.1'],[],['ordered pairs','arrow diagrams']),
('relation_domain_proofs',24,'Prove the domain and image of a relation, including both inclusions','functions',[186,187,188,195],['24.2','24.6'],['relation_diagrams'],['squaring relation','implicit circle relation']),
('trig_domains',24,'Determine domains and images of trigonometric relation rules','functions',[188,189,194],['24.3(a)','24.3(b)'],['relation_diagrams'],['bounded image','undefined periodic inputs']),
('log_radical_domains',24,'Determine domains, images and single-valuedness for logarithmic and radical rules','functions',[188,189,194],['24.3(c)','24.3(d)','24.3(e)'],['relation_diagrams'],['logarithm','multivalued radical','radical rational expression']),
('identity_comparison',24,'Compare a finite modular function with the identity by its ordered pairs','functions',[193,194],['24.4'],['relation_diagrams'],['identity','modular power rule']),
('representative_independence',24,'Prove or disprove that a rule on equivalence classes is well-defined','well_defined',[190,191,192,194,195],['24.5(a)','24.5(b)','24.5(c)','24.5(d)','26.3(a)'],['relation_diagrams'],['different moduli','scaled representative','counterexample representatives']),
('relation_counting',24,'Construct and prove finite bounds for a relation’s domain, image and number of pairs','functions',[186,194,195],['24.7','24.8(a)','24.8(b)','24.8(c)'],['relation_diagrams'],['strict inequalities','function equality case']),
('typed_function_checks',25,'Distinguish a function from a correctly typed map and repair its domain or codomain','functions',[192,193,196,197,204,205],['25.1','25.3(a)','25.3(b)','25.3(c)','26.5(a)'],['relation_diagrams'],['missing input','output outside codomain','duplicate pairs','multivalued input']),
('inverse_relations',25,'Compute an inverse relation and distinguish being a function from being a map B→A','functions',[198,204,205],['25.2','25.4(b)'],['typed_function_checks'],['reverse ordered pairs','inverse domain','unhit codomain elements']),
('image_preimage_computation',25,'Compute images and preimages of subsets, including empty preimages','functions',[199,200,205],['25.4(a)','25.4(c)'],['inverse_relations'],['finite subsets','intervals','inverse relation versus set preimage']),
('image_set_operations',25,'Prove the image-union law and disprove the unrestricted image-intersection equality','proof_sets',[199,200,205],['25.5(a)','25.5(b)'],['image_preimage_computation'],['union equality','intersection counterexample']),
('preimage_set_operations',25,'Prove preimage laws for unions and intersections using membership reasoning','proof_sets',[200,205],['25.6(a)','25.6(b)'],['image_preimage_computation'],['union','intersection']),
('function_equality',25,'Prove or disprove function equality using domains and values, with adjustable codomains','functions',[200,201,205],['25.7(a)','25.7(b)','25.7(c)'],['typed_function_checks','identity_comparison'],['algebraically different rules','different domains','modular comparison']),
('piecewise_well_defined',25,'Verify a piecewise rule and prove a union of functions on a partition is a function','proof_sets',[201,202,203,204,205],['25.8'],['typed_function_checks'],['overlap','coverage','indexed partition proof']),
('finite_function_enumeration',26,'Enumerate maps between small finite sets and classify each map','injectivity',[207,210,213,214],['26.1'],['typed_function_checks'],['A to B','B to A','injective','surjective']),
('injectivity_proofs',26,'Prove or disprove injectivity with legal inputs and justified inferences','injectivity',[206,207,208,209,214],['26.2(a)','26.2(b)','26.2(c)','26.5(b)'],['typed_function_checks'],['integer rule','quadratic collision','rational rule','piecewise cases']),
('surjectivity_proofs',26,'Prove or disprove surjectivity by verifying preimages or a missed codomain value','surjectivity',[210,211,212,214],['26.2(a)','26.2(b)','26.2(c)','26.5(c)'],['typed_function_checks'],['integer parity','real quadratic','rational witness','piecewise cases']),
('modular_bijections',26,'Establish injectivity and surjectivity of a modular map without invalid division','injectivity',[192,213,214],['26.3(b)'],['representative_independence','injectivity_proofs','surjectivity_proofs'],['complete finite check','modular inverse reasoning']),
('construct_function_properties',26,'Construct real functions with each requested combination of injectivity and surjectivity','surjectivity',[208,209,211,212,213,214],['26.4(a)','26.4(b)','26.4(c)','26.4(d)'],['injectivity_proofs','surjectivity_proofs'],['neither','injective only','surjective only','bijective']),
('rational_bijections',26,'Verify a rational map’s type and prove both injectivity and surjectivity','surjectivity',[208,211,212,213,214],['26.5(a)','26.5(b)','26.5(c)'],['injectivity_proofs','surjectivity_proofs'],['excluded domain value','excluded codomain value','both properties']),
('product_domain_maps',26,'Analyze injectivity and surjectivity for a function with ordered-pair inputs','surjectivity',[206,210,214],['26.6'],['injectivity_proofs','surjectivity_proofs'],['two-coordinate collision','integer output witness']),
('injective_inverse_relation',26,'Prove the inverse relation of an injection is a function and is injective','injectivity',[198,213,214,219],['26.7(a)','26.7(b)'],['inverse_relations','injectivity_proofs'],['reversed pairs','uniqueness of original inputs']),
('graph_property_proofs',26,'Translate and prove vertical, horizontal and no-hole graph tests','injectivity',[193,206,209,210,214],['26.8(a)','26.8(b)','26.8(c)','26.8(d)'],['injectivity_proofs','surjectivity_proofs'],['function tests','injectivity equivalence','surjectivity equivalence']),
('composition_computation',27,'Compute compositions and verify that intermediate values are legal','composition',[215,216,218,222],['27.8(b)','27.8(c)'],['typed_function_checks'],['ordered pairs','rule composition','order and domain']),
('composition_implications',27,'Prove valid implications relating a composite and its component maps','composition',[218,219,221],['27.1(a)','27.1(b)'],['composition_computation','injectivity_proofs','surjectivity_proofs'],['injective factors','surjective composite']),
('identity_associativity',27,'Prove identity and associative composition equalities pointwise','composition',[216,217,221,222],['27.2','27.5(b)'],['composition_computation','function_equality'],['identity side','associativity and typing']),
('composition_counterexamples',27,'Decide which composition implications fail and give fully verified counterexamples','composition',[218,219,222],['27.3','27.4'],['composition_implications'],['outer surjective is insufficient','outer injective need not follow']),
('two_sided_inverse',27,'Deduce bijectivity and identify the inverse from two identity compositions','composition',[219,220,221,222],['27.5(a)','27.5(b)'],['identity_associativity','composition_implications','injective_inverse_relation'],['both identities','inverse equality']),
('inverse_composition',27,'Prove the inverse-of-a-composite formula with the correct order and domains','composition',[220,221,222],['27.6'],['two_sided_inverse'],['reverse order','function equality']),
('inverse_formula',27,'Prove a rational map is bijective and find and verify its inverse rule','composition',[220,221,222],['27.7'],['rational_bijections','two_sided_inverse'],['algebraic formula','inverse domain and codomain']),
('finite_iterates',27,'Compute inverse and repeated compositions of a finite permutation, including general n','composition',[216,221,222],['27.8(a)','27.8(d)'],['inverse_relations','composition_computation'],['inverse table','cycle and general iterate']),
('finite_image_bounds',28,'Prove finite image-size bounds and use the exact hypotheses of finite-set theorems','injectivity',[223,224,228],['28.1'],['relation_counting','injectivity_proofs','surjectivity_proofs'],['image bound','finite equal-size equivalence','infinite-set counterexample']),
('pasting_bijections',28,'Construct and prove bijections by pasting maps on matching partitions','surjectivity',[224,225,226,228],['28.2','28.3'],['piecewise_well_defined','injectivity_proofs','surjectivity_proofs'],['component bijections','whole pasted map','integer and product codomains']),
('restrictions',28,'Choose restrictions preserving an image and prove their injectivity properties','injectivity',[227,228],['28.4(a)','28.4(b)','28.4(c)','28.5(a)','28.5(b)'],['image_preimage_computation','injectivity_proofs'],['finite representative choice','arbitrary restriction','bijection onto image']),
('characteristic_identities',28,'Prove characteristic-function formulas for unions and intersections','proof_sets',[226,227,228],['28.6(a)','28.6(b)','28.6(c)'],['piecewise_well_defined'],['disjoint union sum','intersection product','general union correction'])
]

# The finite exit rule and work budget every goal starts with, reviewed or extracted from a course map.
EXIT_CONDITION='A complete uncued diagnostic demonstrating this target, OR fresh independent related and changed-method-selection problems. Then advance and schedule retention review.'

def default_budget(requirements):
    return {'responses':14,'minutes':max(20,len(requirements)*8),'failed_approaches':2}

def initialize(store):
    with store.connect() as c:
        c.executescript('''
        CREATE TABLE IF NOT EXISTS performance_goals(id TEXT PRIMARY KEY,course_id TEXT,section INTEGER,position INTEGER,body TEXT);
        CREATE TABLE IF NOT EXISTS goal_model(goal_id TEXT PRIMARY KEY,status TEXT,retention TEXT,review_due REAL,interval_days REAL,last_practice REAL,body TEXT,updated REAL);
        CREATE TABLE IF NOT EXISTS goal_observations(attempt_id TEXT PRIMARY KEY,goal_id TEXT,phase TEXT,independent INTEGER,outcome TEXT,confidence REAL,assistance TEXT,variation TEXT,assessment_uncertainty TEXT,created REAL);
        CREATE TABLE IF NOT EXISTS goal_hypotheses(id TEXT PRIMARY KEY,goal_id TEXT,attempt_id TEXT,claim TEXT,alternatives TEXT,quote TEXT,status TEXT,created REAL);
        CREATE TABLE IF NOT EXISTS goal_decisions(id TEXT PRIMARY KEY,session_id TEXT,goal_id TEXT,action TEXT,reason TEXT,next_goal TEXT,checkpoint TEXT,created REAL);
        CREATE TABLE IF NOT EXISTS goal_confidence(attempt_id TEXT PRIMARY KEY,value REAL,reported REAL);
        CREATE TABLE IF NOT EXISTS goal_assistance(id TEXT PRIMARY KEY,session_id TEXT,question_id TEXT,kind TEXT,level INTEGER,created REAL);
        CREATE TABLE IF NOT EXISTS goal_help_content(assistance_id TEXT PRIMARY KEY,body TEXT);
        ''')
        if c.execute("SELECT id FROM courses WHERE id='math290'").fetchone():
            for pos,(slug,section,target,skill,pages,refs,pre,variations) in enumerate(GOALS):
                body={'id':'m290.'+slug,'course_id':'math290','section':section,'target':target,'topic_id':'math290.'+skill,'source_pages':pages,
                    'exercises':refs,'prerequisites':['m290.'+p for p in pre],'variations':variations,
                    'version':6,'requirements':REQUIREMENTS[slug],
                    'difficulty':'Doud–Nielsen section exercises at their stated level; preserve instructions about proofs, examples and diagrams.',
                    'exit_condition':EXIT_CONDITION,
                    'budget':default_budget(REQUIREMENTS[slug])}
                c.execute('INSERT OR IGNORE INTO performance_goals VALUES (?,?,?,?,?)',(body['id'],'math290',section,pos,dumps(body)))
                existing=json.loads(c.execute('SELECT body FROM performance_goals WHERE id=?',(body['id'],)).fetchone()[0])
                if existing.get('version',0)<6:
                    # Only future sessions use the new contract; saved sessions keep
                    # the exact contract they started with.
                    c.execute('UPDATE performance_goals SET body=? WHERE id=?',(dumps(body),body['id']))
                c.execute('INSERT OR IGNORE INTO goal_model VALUES (?,?,?,?,?,?,?,?)',(body['id'],'unassessed','unknown',0,1,0,'{}',time.time()))
            # User-requested scope is prospective; existing frozen sessions retain their plan.
            if not c.execute("SELECT 1 FROM meta WHERE key='scope_24_28_v1'").fetchone():
                c.execute("UPDATE courses SET scope=?,goal='Solve unfamiliar section 24–28 exercise types independently, then demonstrate retention after a delay.',plan_version=plan_version+1 WHERE id='math290'",(SCOPE,))
                c.execute("INSERT INTO meta VALUES ('scope_24_28_v1',?)",(dumps({'source':'teaching_loop.md','date':time.time()}),))
    # The shared ledger and knowledge graph live beside the goal tables. install() opens its
    # own transaction, so it runs after the block above. Older evidence is mirrored once.
    from . import course_math290,kgraph,math_evidence,registry
    from .coredb import meta_get
    math_evidence.ensure_schema(store);registry.ensure_schema(store);kgraph.ensure_schema(store)
    if store.one("SELECT id FROM courses WHERE id='math290'"):registry.install(store,course_math290.SPEC)
    if meta_get(store,math_evidence.BACKFILL_MARK) is None:math_evidence.backfill(store)

def goals(store,course_id):
    return [json.loads(r['body']) for r in store.rows('SELECT body FROM performance_goals WHERE course_id=? ORDER BY position',(course_id,))]

def goal(store,goal_id,course_id=None):
    r=store.one('SELECT body FROM performance_goals WHERE id=?',(goal_id,))
    g=json.loads(r['body']) if r else None
    return g if g and (not course_id or g['course_id']==course_id) else None

def exercise_number(ref):
    return re.match(r'\d+\.\d+',ref)[0]
