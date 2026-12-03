from dataclasses import replace
from types import SimpleNamespace

from woodagain.semester_editions.service import head
from woodagain.reuse_profile.service import prepare
from woodagain.course_search.contracts import Hit
from woodagain.course_search.service import retrieve
from woodagain.revisit_limits.contracts import ReuseProfile
from woodagain.revisit_limits.limits_rules import evaluate
from woodagain.revisit_limits.service import decide
from woodagain.attendance_events.service import snapshot
from woodagain.primitives import Problem, RequestFrame
from tests import Workspace


class TestDecision(Workspace):
    def choose(self, *, facts=None, altered=None, at=None):
        with self.desk.store.transaction() as tx:
            edition=head(tx)
            live=snapshot(tx,edition,self.at if at is None else at)
        frame=RequestFrame.read({**self.case['normal'],'facts':facts or self.case['normal']['facts'],
                                'at':self.at if at is None else at},self.reader)
        terms=prepare(frame,edition)
        supply=retrieve(terms,edition,frame,live)
        if altered is not None:
            hits=[]
            for hit in supply.hits:
                row=hit.row
                if row['key']=='desk-a':
                    row={**row,'fields':{**row['fields'],**altered}}
                hits.append(replace(hit,row=row))
            supply=replace(supply,hits=tuple(hits))
        return decide(supply,live,frame,terms),supply

    def test_business_rules_select_expected_result(self):
        self.install_catalog()
        self.install_observations()
        choices, evidence=self.choose()
        self.assertGreater(len(evidence.hits),0)
        self.assertEqual(choices.allowed[0].reason,self.case['expect']['baseline'])
        self.assertTrue(choices.allowed[0].details)

    def test_material_or_tool_unavailable(self):
        self.install_catalog()
        self.install_observations()
        choices, _ = self.choose(facts={**self.case['normal']['facts'], **{'tools': ['mallet']}})
        self.assertIn('MATERIAL_OR_TOOL_UNAVAILABLE',{entry.reason for entry in choices.withheld})

    def test_domain_signal_changes_fulfillment_or_visible_results(self):
        self.install_catalog()
        self.install_observations()
        before,_=self.choose()
        for event in self.case['after']:
            self.desk.update(event)
        after,_=self.choose(at=self.at+90)
        evidence = [(r.hit.row['key'],r.reason,r.details) for r in after.allowed]
        previous = [(r.hit.row['key'],r.reason,r.details) for r in before.allowed]
        self.assertNotEqual(evidence,previous)
        self.assertIn('RECENT_EXPOSURE_LIMIT', {entry.reason for entry in after.withheld})

    def test_each_candidate_has_exactly_one_disposition(self):
        self.install_catalog()
        self.install_observations()
        choices, supply=self.choose()
        accepted=[entry.hit.row['key'] for entry in (*choices.allowed,*choices.withheld)]
        self.assertCountEqual(accepted,[hit.row['key'] for hit in supply.hits])
        self.assertTrue(all(hit.hit.edition==1 for hit in choices.allowed))

    def test_rejects_unknown_request_facts(self):
        self.install_catalog()
        with self.assertRaisesRegex(Problem,'UNKNOWN_QUERY_FACT'):
            self.choose(facts={**self.case['normal']['facts'],'undefined-runtime-fact':123})

    def test_empty_query_evidence_does_not_admit_out_of_domain_candidate(self):
        self.install_catalog()
        request={**self.case['normal'],'query':'zxqvvpermuted','request':'foreign-input'}
        result=self.desk.lookup(request,self.reader)
        self.assertEqual(result['rows'],[])
        self.assertEqual(result['metrics']['considered'],0)


class TestRotation(Workspace):
    def artisan(self, **overrides):
        values = {'materials':('frame','hardwood'),'tools':('square',),'skill':1,'hours':3,
                  'frequency_cap':2,'profile':'unit','backfill':'defer'}
        values.update(overrides)
        return ReuseProfile(**values)

    def hit(self, key, facilitator, materials, score, seats=4):
        row = {'key':key,'revision':1,'opens':0,'closes':4102444800,
               'fields':{'facilitator':facilitator,'free_seats':seats,'hours':1,
                         'materials':materials,'skill':0,'tools':['square']}}
        return Hit(row, score, ('lexical',), (), 1)

    def order(self, hits):
        return evaluate(tuple(hits), self.artisan(), SimpleNamespace(at=1000), {}, None)

    def test_rotation_band_keeps_low_fit_tail_behind_matched_sessions(self):
        # A low-fit tail session must not jump ahead of well-matched ones purely by rotation.
        decisions = self.order([
            self.hit('matched-a','xiong',['frame','hardwood'],0.05),
            self.hit('matched-b','xiong',['frame','hardwood'],0.04),
            self.hit('tail','meng',['frame','offcut','ply','glue','ash'],0.05),
        ])
        allowed = [entry.hit.row['key'] for entry in decisions if entry.eligible]
        self.assertEqual(allowed, ['matched-a','matched-b','tail'])

    def test_rotation_diversifies_facilitators_within_band(self):
        # Comparable scores still alternate facilitators instead of filling the screen with one.
        decisions = self.order([
            self.hit('lead','xiong',['frame','hardwood'],0.06),
            self.hit('peer','meng',['frame','hardwood'],0.04),
            self.hit('next','xiong',['frame','hardwood'],0.05),
        ])
        allowed = [entry.hit.row['key'] for entry in decisions if entry.eligible]
        self.assertEqual(allowed, ['lead','peer','next'])

    def test_capacity_vacancy_is_scored_and_marked(self):
        decisions = self.order([
            self.hit('full','xiong',['frame','hardwood'],0.06,seats=0),
            self.hit('open','meng',['frame','hardwood'],0.05),
        ])
        by_key = {entry.hit.row['key']:entry for entry in decisions}
        self.assertFalse(by_key['full'].eligible)
        self.assertEqual(by_key['full'].reason,'SESSION_NOT_BOOKABLE')
        self.assertEqual(by_key['full'].details['cause'],'capacity')
        self.assertEqual(by_key['full'].details['roster_rank'],1)
        self.assertEqual(by_key['open'].details['roster_rank'],2)

    def test_unknown_backfill_mode_rejected(self):
        with self.assertRaisesRegex(Problem,'UNKNOWN_BACKFILL_MODE'):
            ReuseProfile.read({'materials':['frame'],'tools':['square'],'skill':1,'hours':2,
                               'frequency_cap':2,'profile':'p','backfill':'shuffle'})

    def install_capacity_plan(self):
        feed = {'batch':'capacity-plan','rows':[
            {'key':'full-frame','revision':1,'label':'相框裁切组','body':'木作旧料相框使用手锯和直角尺。',
             'market':'studio','group':'north','opens':self.at-3600,'closes':self.at+28800,
             'audience':['reader','reviewer'],'tags':['木作','旧料'],
             'fields':{'facilitator':'xiong','free_seats':0,'hours':2,'materials':['frame','hardwood'],
                       'skill':1,'tools':['hand-saw','square']}},
            {'key':'open-box','revision':1,'label':'旧盒榫接组','body':'木作旧料盒用木槌试榫。',
             'market':'studio','group':'south','opens':self.at-3600,'closes':self.at+28800,
             'audience':['reader','reviewer'],'tags':['木作','旧料'],
             'fields':{'facilitator':'meng','free_seats':4,'hours':3,'materials':['box','hardwood','ash'],
                       'skill':1,'tools':['mallet','square']}},
        ]}
        self.desk.stage(feed)
        self.desk.release({'batch':'capacity-plan','expected':0,'aliases':self.case['aliases'],'at':self.at})

    def capacity_query(self, backfill, request):
        facts = {'frequency_cap':2,'hours':3,'materials':['frame','box','hardwood'],'profile':'cap-guest',
                 'skill':1,'tools':['hand-saw','square','mallet']}
        if backfill is not None:
            facts['backfill'] = backfill
        return {'at':self.at,'request':request,'query':'看 改旧木框','facts':facts,'limit':5}

    def test_capacity_vacancy_follows_backfill_configuration(self):
        self.install_capacity_plan()
        slid = self.desk.lookup(self.capacity_query(None,'capacity-slide'), self.reader)
        self.assertEqual([row['key'] for row in slid['rows']], ['open-box'])
        self.assertEqual(slid['rows'][0]['rank'], 1)
        seat = slid['business_checks']['practice_seat']
        self.assertEqual(seat['backfill']['mode'], 'defer')
        self.assertEqual(seat['backfill']['vacancies'], [{'key':'full-frame','rank':1,'action':'deferred'}])
        self.assertEqual(slid['filters'], {'SESSION_NOT_BOOKABLE':1})
        self.assertEqual(slid['metrics']['considered'], slid['metrics']['eligible']+slid['metrics']['withheld'])

        held = self.desk.lookup(self.capacity_query('leave_empty','capacity-hold'), self.reader)
        self.assertEqual([row['key'] for row in held['rows']], ['open-box'])
        self.assertEqual(held['rows'][0]['rank'], 2)
        held_seat = held['business_checks']['practice_seat']
        self.assertEqual(held_seat['backfill']['mode'], 'leave_empty')
        self.assertEqual(held_seat['backfill']['vacancies'], [{'key':'full-frame','rank':1,'action':'left_empty'}])
        self.assertEqual(held['metrics']['rendered'], 1)

    def test_suspended_session_drops_out_and_roster_rejudges(self):
        self.install_catalog()
        self.install_observations()
        before = self.desk.lookup(self.case['normal'], self.reader)
        self.assertEqual([row['key'] for row in before['rows']], ['desk-b','desk-a'])
        self.desk.update({'event':'halt-desk-b','kind':'block','target':'desk-b','revision':1,
                          'at':self.at+30,'data':{}})
        after = self.desk.lookup({**self.case['normal'],'request':'after-halt','at':self.at+30}, self.reader)
        self.assertEqual([row['key'] for row in after['rows']], ['desk-a'])
        self.assertEqual(after['metrics']['indexed'], before['metrics']['indexed']-1)
