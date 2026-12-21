"""Offline diagnostics. Supplied observations never grant execution or signoff."""
from .fingerprint import sha256_json
from .physical_query import packing


def _natural(x):
    if type(x) is not int or x < 0:
        raise ValueError("Expected nonnegative integer")
    return x


def _width(lower, upper, bits, signed=False):
    if (type(signed) is not bool or type(lower) is not int or type(upper) is not int
            or lower > upper or not 1 <= _natural(bits) <= 4096):
        raise ValueError("Invalid range or width")
    lo = -(1 << (bits-1)) if signed else 0
    hi = (1 << (bits-int(signed))) - 1
    required = (1+max(0,upper,~lower).bit_length() if signed else
                max(1,upper.bit_length()) if lower>=0 else None)
    bad = next((x for x in (lower,upper) if not lo<=x<=hi),None)
    return dict(status="failed" if bad is not None else "passed", minimum_bits=required,
                witness=bad, wrapped=None if bad is None else (bad-lo)%(1<<bits)+lo,
                range_proven=False)


def _budget(ceiling, spent, reserved, experiments):
    remaining = _natural(ceiling)-_natural(spent)-_natural(reserved)
    if not isinstance(experiments,dict) or not experiments:
        raise ValueError("Declare experiment names and outstanding measurement IDs")
    costs = {}
    ids = set()
    for name, group in experiments.items():
        if (not name or not isinstance(group,list)
                or any(not isinstance(x,str) or not x.strip() for x in group)):
            raise ValueError("Invalid measurement set")
        ids.update(group)
        costs[name] = len(set(group))
    return dict(status="blocked" if len(ids)>remaining else "report-only",
                available=remaining, needed=len(ids), per_experiment=costs,
                shared_savings=sum(costs.values())-len(ids), outstanding=sorted(ids),
                shortfall=max(0,len(ids)-remaining), execution_authorized=False)


def _trace(samples):
    if not isinstance(samples,list) or not samples:
        raise ValueError("Empty or invalid capture")
    accepted = []
    held = None
    for cycle,s in enumerate(samples):
        if (not isinstance(s,dict) or set(s)!={"valid","ready","payload"}
                or any(type(s[k]) is not bool for k in ("valid","ready"))):
            raise ValueError("One valid, ready, payload sample per cycle required")
        if held is not None and (not s["valid"] or s["payload"]!=held):
            return accepted,("unstable-under-backpressure",cycle)
        if s["valid"]:
            if not isinstance(s["payload"],str) or not s["payload"]:
                raise ValueError("Use a nonempty canonical payload including sidebands")
            if s["ready"]:
                accepted.append((cycle,s["payload"]))
                held = None
            else:
                held = s["payload"]
    return accepted,("pending",len(samples)-1) if held is not None else None


def _stream(reference, candidate, min_delay=0, max_delay=0):
    if _natural(min_delay)>_natural(max_delay):
        raise ValueError("Invalid latency window")
    a,ea = _trace(reference)
    b,eb = _trace(candidate)
    def issue(reason,index,status,**details):
        return dict(status=status,reason=reason,transaction=index,
                    reference_window=a[max(0,index-2):index+2],
                    candidate_window=b[max(0,index-2):index+2],**details)
    if ea or (eb and eb[0]=="unstable-under-backpressure"):
        return issue("invalid-reference" if ea else eb[0],len(a if ea else b),
                     "incomplete" if ea else "failed",cycle=(ea or eb)[1])
    if not a:
        return issue("empty-reference",0,"incomplete")
    for i,((ta,x),(tb,y)) in enumerate(zip(a,b)):
        if x!=y or not min_delay<=tb-ta<=max_delay:
            return issue("payload" if x!=y else "latency",i,"failed",delay=tb-ta)
    if len(b)>len(a):
        return issue("extra",len(a),"failed")
    if len(b)<len(a):
        expired = len(candidate)>a[len(b)][0]+max_delay
        return issue("missing" if expired else "short-capture",len(b),"failed" if expired else "incomplete")
    if eb or len(candidate)<len(reference)+max_delay:
        return issue("short-capture",len(a),"incomplete")
    return dict(status="passed",transactions=len(a))


def _memory(samples, width, latency=1, policy="observe"):
    """Pair synchronous same-address requests with actual consumer samples."""
    if (not isinstance(samples,list) or not samples or not 1<=_natural(width)<=4096
            or not 1<=_natural(latency)<=4096 or policy not in ("observe","forbid","forward")):
        raise ValueError("Expected synchronous samples, width, latency and collision policy")
    first=None
    for i,s in enumerate(samples):
        if (not isinstance(s,dict) or set(s)!={"cycle","read","write","din","dout","consume"}
                or type(s["consume"]) is not bool):
            raise ValueError("Invalid memory sample")
        cycle=_natural(s["cycle"])
        if i==0:
            first=cycle
        if cycle!=first+i:
            raise ValueError("Memory cycles must be consecutive")
        for key in ("read","write"):
            if s[key] is not None:
                _natural(s[key])
        for key in ("din","dout"):
            value=s[key]
            if not isinstance(value,str) or len(value)!=width or set(value)-set("01xz"):
                raise ValueError("Expected width-matched lowercase 01xz words")
    counts=dict(collisions=0,unused=0,pending=0,active=0,unknown_output=0,unresolved=0,violations=0)
    witness=None
    for i,s in enumerate(samples):
        if s["write"] is None or s["write"]!=s["read"]:
            continue
        counts["collisions"]+=1
        if i+latency>=len(samples):
            counts["pending"]+=1
            continue
        result=samples[i+latency]
        if not result["consume"]:
            counts["unused"]+=1
            continue
        counts["active"]+=1
        word=result["dout"]
        unknown=bool(set(word)-set("01"))
        counts["unknown_output"]+=int(unknown)
        uncertain=unknown or (policy=="forward" and bool(set(s["din"])-set("01")))
        fail=policy=="forbid" or (policy=="forward" and not uncertain and word!=s["din"])
        counts["violations"]+=int(fail)
        counts["unresolved"]+=int(uncertain and not fail)
        if witness is None and (fail or uncertain):
            witness=dict(issue=s["cycle"],consume=result["cycle"],address=s["read"],
                         written=s["din"],observed=word,reason="policy" if fail else "unknown")
    status=("failed" if counts["violations"] else
            "incomplete" if counts["pending"] or counts["unresolved"] else
            "report-only" if policy=="observe" else
            "incomplete" if policy=="forward" and not counts["active"] else "passed")
    return dict(status=status,policy=policy,latency=latency,counts=counts,first_issue=witness,
                window=[first,samples[-1]["cycle"]],coverage=bool(counts["active"]))


def _search(observations, baseline, orders, attempts, seconds, direction="minimize"):
    """Equal-budget prefix replay. Outsider knowledge is not a live policy."""
    from .exploration import _number
    if (not isinstance(observations,list) or not 2<=len(observations)<=256 or
            not isinstance(orders,dict) or not 1<=len(orders)<=32 or
            direction not in ("minimize","maximize") or not 1<=_natural(attempts)<=len(observations)
            or _number(seconds)<=0 or not isinstance(baseline,str)):
        raise ValueError("Expected measured observations, orders and positive caps")
    table={}
    contexts=set()
    for r in observations:
        if not isinstance(r,dict) or set(r)!={"id","context","seconds","value","feasible"}:
            raise ValueError("Require ID, context, seconds, value and feasibility")
        if (not all(isinstance(r[k],str) and r[k].strip() for k in ("id","context"))
                or r["id"] in table or type(r["feasible"]) is not bool or _number(r["seconds"])<=0):
            raise ValueError("Invalid or duplicate observation")
        _number(r["value"])
        table[r["id"]]=r
        contexts.add(r["context"])
    if len(contexts)!=1 or baseline not in table or not table[baseline]["feasible"]:
        raise ValueError("Require one context and a feasible baseline")
    sign=1 if direction=="maximize" else -1
    def gain(key):
        return sign*(table[key]["value"]-table[baseline]["value"])
    optimum=max(gain(k) for k,r in table.items() if r["feasible"])
    results={}
    for name,order in orders.items():
        if (not name or not isinstance(order,list) or len(order)!=len(table)-1
                or set(order)!=set(table)-{baseline}):
            raise ValueError("Each order must include every nonbaseline design once")
        cost=0
        best=None
        history=[]
        stop="exhaustive"
        for key in [baseline,*order]:
            if len(history)>=attempts:
                stop="attempt-limit"
                break
            if cost+table[key]["seconds"]>seconds:
                stop="time-limit"
                break
            cost+=table[key]["seconds"]
            if table[key]["feasible"] and (best is None or gain(key)>gain(best)):
                best=key
            history.append(dict(id=key,elapsed=cost,incumbent=best,gain=gain(best)))
        results[name]=dict(history=history,stop=stop,spent_seconds=cost,
                           observed_regret=None if best is None else optimum-gain(best))
    return dict(status="report-only",orders=results,observed_best_gain=optimum,
                baseline_counted=True,historical_only=True,selected=None)


def review(kind, inputs):
    if not isinstance(inputs,dict):
        raise ValueError("Expected a JSON object")
    handlers = {"width":_width,"stream":_stream,"budget":_budget,"memory":_memory,"search":_search}
    if kind=="packing" and set(inputs)=={"report"} and isinstance(inputs["report"],str):
        data = packing(inputs["report"])
        result = dict(status="report-only" if data["slice_counts_match"] else "incomplete",packing=data)
    elif kind in handlers:
        try:
            result = handlers[kind](**inputs)
        except TypeError as exc:
            raise ValueError("Check inputs for "+kind) from exc
    else:
        raise ValueError("Expected stream, width, budget, memory, search or packing")
    return dict(result,kind=kind,scope="provided-observations",commands_launched=False,
                input_sha256=sha256_json([kind,inputs]),signoff=False)
