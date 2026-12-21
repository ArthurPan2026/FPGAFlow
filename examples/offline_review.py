"""Three deterministic diagnostics for an installed wheel. No FPGA tools needed."""
from fpga_flow import __version__
from fpga_flow.design_review import review
import json


def main():
    trace = [
        dict(cycle=3,read=0,write=0,din="11",dout="00",consume=False),
        dict(cycle=4,read=1,write=None,din="00",dout="xx",consume=True),
    ]
    unknown = review("memory",dict(samples=trace,width=2,policy="forward"))
    trace[1]["dout"] = "11"
    forwarded = review("memory",dict(samples=trace,width=2,policy="forward"))
    budget = review("budget",dict(ceiling=2,spent=0,reserved=0,
                                  experiments={"left":["base","A"],"right":["base","B"]}))
    states = [v["status"] for v in (unknown,forwarded,budget)]
    if states != ["incomplete","passed","blocked"] or budget["needed"] != 3:
        raise RuntimeError("Unexpected diagnostic results")
    print(json.dumps(dict(version=__version__,unknown=states[0],forwarded=states[1],
                          budget=states[2],required=budget["needed"],signoff=False)))


if __name__=="__main__":
    main()
