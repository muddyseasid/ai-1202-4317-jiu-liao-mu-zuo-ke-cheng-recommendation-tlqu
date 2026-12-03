from ..primitives import Problem
from collections import Counter

from .contracts import allow, refuse


# Facilitator rotation may only reorder sessions whose fused score stays within
# this band of the best remaining score. A low-fit tail session can never move
# ahead of a well-matched one purely through rotation, while comparable
# sessions still alternate facilitators so one instructor cannot fill the
# whole first screen. The band stays below the per-impression penalty (0.8)
# and below the fit step of a two-material session (1.0).
ROTATION_BAND = 0.6


def unseen_exposures(es, member, instant):
    return {impression['receipt'] for impression in es if impression['arm'] == member and instant-impression['at'] < 7*86400}


def rotate(scored):
    """Order scored candidates by relevance, rotating facilitators inside the band."""
    remaining = sorted(scored, key=lambda entry: (-entry[1], entry[0].row['key']))
    seen = Counter()
    ordered = []
    while remaining:
        lead = remaining[0][1]
        band = [entry for entry in remaining if lead-entry[1] <= ROTATION_BAND]
        chosen = min(band, key=lambda entry: (seen[entry[0].row['fields']['facilitator']],-entry[1],entry[0].row['key']))
        remaining.remove(chosen)
        seen[chosen[0].row['fields']['facilitator']] += 1
        ordered.append(chosen)
    return ordered


def evaluate(hits, artisan, frame, states, intent):
    scored, no_session = [], []
    for hit in hits:
        sheet = hit.row['fields']
        matched = set(artisan.materials) & set(sheet['materials'])
        if not matched or not set(sheet['tools']).issubset(artisan.tools):
            no_session.append(refuse(hit, 'MATERIAL_OR_TOOL_UNAVAILABLE'))
            continue
        if sheet['skill'] > artisan.skill or sheet['hours'] > artisan.hours:
            no_session.append(refuse(hit, 'SESSION_NOT_BOOKABLE'))
            continue
        observed = states.get(hit.row['key'])
        dates = unseen_exposures(observed.exposure if observed else (), artisan.profile, frame.at)
        if len(dates) >= artisan.frequency_cap:
            no_session.append(refuse(hit, 'RECENT_EXPOSURE_LIMIT', times=len(dates)))
            continue
        base = len(matched)/max(1,len(set(sheet['materials'])))
        score = base*2 + hit.score - len(dates)*0.8
        scored.append((hit, score, len(dates), sorted(matched), sheet['free_seats'] > 0))
    picked = []
    for rank, (hit, score, count, overlap, bookable) in enumerate(rotate(scored), 1):
        local = hit.row['fields']['facilitator']
        evidence = dict(facilitator=local, material_overlap=overlap, prior_impressions=count, roster_rank=rank)
        if bookable:
            picked.append(allow(hit, 'SESSION_SUGGESTED', score, **evidence))
        else:
            picked.append(refuse(hit, 'SESSION_NOT_BOOKABLE', cause='capacity', **evidence))
    return picked + no_session


def facilitator_usage(entries):
    groups = Counter(course.details['facilitator'] for course in entries)
    return {'facilitators': dict(sorted(groups.items())), 'bookable_sessions': sum(groups.values())}



def reuse_workbench(hit, requirements, frame):
    """Only materials supplied by this attendee count toward the fit."""
    listing = hit.row
    row = listing['fields']
    value = len(set(row['materials']) & set(requirements.materials))
    return {
        'covered_material_types': round(value, 6),
        'published_materials': row['materials'],
        'listing_revision': listing['revision'],
        'record_opens': listing['opens'],
        'record_closes': listing['closes'],
    }


def verify_need(self):
    if not self.materials or not self.tools:
        raise Problem('MATERIAL_TOOL_LIST_REQUIRED')



def course_disposition(requirements, confirmed, excluded, limit):
    review = {
        'max_prior_exposures': requirements.frequency_cap,
        'materials_available': len(requirements.materials),
        'available_hours': requirements.hours,
    }
    effects = {reason:0 for reason in ('RECENT_EXPOSURE_LIMIT', 'SESSION_NOT_BOOKABLE')}
    measurements = {}
    for decision in confirmed:
        part = decision.details.get('prior_impressions')
        if part is not None:
            measurements[decision.hit.row['key']] = part
    vacancies = []
    for deferred in excluded:
        restriction = deferred.reason
        if restriction in effects:
            effects[restriction] += 1
        if restriction == 'SESSION_NOT_BOOKABLE' and deferred.details.get('cause') == 'capacity':
            rank = deferred.details.get('roster_rank')
            if rank is not None and rank <= limit:
                vacancies.append({'key': deferred.hit.row['key'], 'rank': rank,
                                  'action': 'left_empty' if requirements.backfill == 'leave_empty' else 'deferred'})
    review['dispositions'] = effects
    review['observed_prior_impressions'] = measurements
    review['material_checks_complete'] = all(item.hit.row['revision']>0 for item in confirmed)
    review['facilitator_usage'] = facilitator_usage(confirmed)
    review['backfill'] = {'mode': requirements.backfill, 'vacancies': vacancies}
    return {'practice_seat':review}
