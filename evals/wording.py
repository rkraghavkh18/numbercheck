"""How the made-up reports say things. The development and the final set share no sentence.

{a}, {b}, {c} are numbers. <up|down> is the word for the direction the number has. Other names in
braces are the company's words and the period.
"""

from __future__ import annotations

DEV: dict[str, list[str]] = {
    "total": [
        "{T} came to {a} in {P}, <up|down> {b} from {c} in {Q}.",
        "{T} <rose|fell> {b} to {a} in {P}, from {c} in {Q}.",
    ],
    "place_share": [
        "{D} contributed {a}, or {b} of {t}.",
        "{b} of {t} came from {D}, which earned {a}.",
    ],
    "place_move": [
        "{D} <rose|fell> {a} to {b}.",
        "{D} was <up|down> {a} on {Q}, at {b}.",
    ],
    "kind_share": ["{E} made up {a} of {t}."],
    "kind_value": ["{E} earned {a}."],
    "units": ["We handled {a} {u}, {b} <more|fewer> than the {c} of {Q}."],
    "left_out": ["{a} of {b} {records} were {bad}, worth {c}."],
    "average": ["The average {good} {record} was worth {a}."],
    "average_units": ["There were {a} {u} in the average {good} {record}."],
    "margin": ["Gross margin was {a}, <up|down> {b} on {Q}."],
    "above_share": ["{Records} above {a} made up {b} of {t}."],
    "above_count": ["{b} {good} {records} were above {a}."],
    "month": ["{M} alone brought in {a}."],
    "gap": ["{D} earned {a} <more|less> than {F}."],
    "gap_before": ["In money, {t} {was} {a} <above|below> {Q}."],
    "times": ["{D} earned {a} times as much as {F}."],
    "largest": ["The largest {good} {record} was worth {a}."],
    "who": ["{a} different {who} bought from us."],
    "year": ["{T} {was} {a} <higher|lower> than in the same {span} of last year."],
    "target": ["{D} reached {a} of its target for the {span}."],
    "outside": [
        "Customer satisfaction stood at {percent}.",
        "The website had {count} visits.",
        "Staff turnover was {percent}.",
        "We answered {percent} of calls within a minute.",
    ],
    "forecast": ["We expect {t} of {a} next {span}."],
    "define": [
        "{Left} are left out of every figure, except where we count them.",
        "All amounts leave out {left}, and so do all counts unless they are about them.",
    ],
    "define_margin": ["Gross margin is {t} less {costs}, as a share of {t}."],
    "title": ["{name}: business review, {period}"],
    "first": ["Overview"],
    "second": ["By {place}", "In detail"],
    "third": ["Other points"],
    "table": ["The table shows {t} by {row}."],
    "filler": [
        "The team moved to a new planning tool in the spring.",
        "Demand held up well after a slow start.",
        "Prices were left unchanged.",
    ],
}

FINAL: dict[str, list[str]] = {
    "total": [
        "At {a}, {t} in {P} {was} {b} <higher|lower> than in {Q}, when {it} stood at {c}.",
        "We booked {t} of {a} in {P}. That is {b} <more|less> than the {c} of {Q}.",
        "{Q} had brought in {c} of {t}. In {P} the figure <climbed|slipped> by {b} and ended at {a}.",
        "With {t} of {a}, {P} finished {b} <ahead of|behind> {Q} ({c}).",
        "{T} went from {c} in {Q} to {a} in {P}, <a gain|a loss> of {b}.",
    ],
    "place_share": [
        "{D} brought in {a}, which is {b} of all {t}.",
        "{D}'s share of {t} was {b}, worth {a}.",
        "{D} made {a} in {P}, equal to {b} of the company's {t}.",
        "Of all {t}, {a} was earned {at} {D}. That is {b} of the whole.",
    ],
    "place_move": [
        "Compared with {Q}, {D} <gained|lost> {a} and now stands at {b}.",
        "{T} {at} {D} <grew|shrank> by {a}, to {b}.",
        "{D} ended {P} at {b}, {a} <better|worse> than {Q}.",
        "{D} <picked up|gave up> {a} against {Q} and finished on {b}.",
    ],
    "kind_share": [
        "{E} were good for {a} of {t}.",
        "Measured by {t}, {E} had a share of {a}.",
        "{E} now stand for {a} of {t}.",
    ],
    "kind_value": [
        "{E} were worth {a} in {P}.",
        "{E} added a further {a}.",
    ],
    "units": [
        "{U} reached {a}, against {c} in {Q}, <a rise|a drop> of {b}.",
        "The number of {u} <went up|went down> from {c} to {a}, or by {b}.",
        "Volume was {a} {u} in {P}. {Q} had {c}, so this is {b} <more|less>.",
    ],
    "left_out": [
        "Out of {b} {records}, {a} were {bad}; together they were worth {c}.",
        "We had {b} {records} in all, of which {a} were {bad} ({c}).",
        "{a} {records} out of {b} ended up {bad}, with a value of {c}.",
    ],
    "average": [
        "On average, a {good} {record} brought in {a}.",
        "{T} per {good} {record} came to {a}.",
        "A typical {good} {record} was worth {a}, taking the plain average.",
    ],
    "average_units": [
        "The average {good} {record} came to {a} {u}.",
        "Each {good} {record} held {a} {u} on average.",
    ],
    "margin": [
        "The gross margin <widened|narrowed> by {b} to {a}.",
        "We kept {a} of {t} as gross margin, {b} <more|less> than in {Q}.",
        "Gross margin stood at {a}, {b} <higher|lower> than in {Q}.",
    ],
    "above_share": [
        "Large {records}, meaning those over {a}, brought in {b} of {t}.",
        "{b} of {t} came from {good} {records} worth more than {a}.",
    ],
    "above_count": [
        "{b} {good} {records} came in at more than {a}.",
        "We had {b} {good} {records} of over {a} each.",
    ],
    "month": [
        "The best month was {M}, with {t} of {a}.",
        "{a} of the {span}'s {t} was earned in {M}.",
    ],
    "gap": [
        "{D} finished {a} <ahead of|behind> {F}.",
        "The gap between {D} and {F} was {a}.",
    ],
    "gap_before": [
        "Set against {Q}, {t} <increased|decreased> by {a}.",
        "{T} came in {a} <above|below> {Q}.",
    ],
    "times": [
        "By {t}, {D} was {a} times the size of {F}.",
        "{D} brought in {a} times what {F} did.",
    ],
    "largest": [
        "The biggest single {good} {record} came to {a}.",
        "Our top {good} {record} brought in {a}.",
    ],
    "who": [
        "We served {a} {who} in {P}.",
        "Business came from {a} separate {who}.",
    ],
    "year": [
        "Year on year, {t} <advanced|declined> {a}.",
        "Against the same {span} a year ago, {t} <gained|lost> {a}.",
    ],
    "target": [
        "{D} delivered {a} of the revenue planned for it.",
        "The plan for {D} was {b}, and it achieved {a} of that.",
    ],
    "outside": [
        "In our survey, {percent} of customers said they would come back.",
        "The wider market grew {percent} over the same period.",
        "We trained {count} members of staff.",
        "Energy use fell {percent}.",
        "Complaints were settled within {count} hours on average.",
        "Our newsletter now goes to {count} readers.",
    ],
    "forecast": [
        "For the {span} ahead we are planning on {t} of {a}.",
        "Management is aiming for {a} in the coming {span}.",
    ],
    "define": [
        "Throughout this review, {left} are not counted, except where we mention them by name.",
        "Figures exclude {left} unless we say otherwise.",
        "Everything below is for {good} {records} only, apart from the lines on {bad} ones.",
    ],
    "define_margin": [
        "By gross margin we mean what is left of {t} after {costs}, in percent of {t}.",
        "Gross margin: {t} minus {costs}, divided by {t}.",
    ],
    "title": [
        "{name}, {period}: how we did",
        "Management report for {period}, {name}",
        "{name} performance summary ({period})",
    ],
    "first": ["Headlines", "The {span} at a glance", "Summary"],
    "second": ["Where it came from", "{Place} by {place}", "A closer look"],
    "third": ["Further notes", "Volumes and customers", "Also worth knowing"],
    "table": [
        "Here is {t} split by {row}.",
        "{T} by {row}:",
        "The breakdown by {row} is as follows.",
    ],
    "filler": [
        "The new depot opened on time.",
        "Several long-standing contracts were renewed.",
        "Weather played a smaller part than we had feared.",
        "The finance team has reviewed these pages.",
        "We hired a new head of operations.",
    ],
}

ABOUT = {
    "dev": {"about": ["about", "around"], "under": ["nearly"], "over": ["over"]},
    "final": {
        "about": ["roughly", "some", "approximately"],
        "under": ["almost", "just under"],
        "over": ["just over", "more than"],
    },
}
