
import random
import time
from itertools import combinations

from poker.action import Action
from poker.game_state import GameState

# ----------------------------------------------------------------------------
# Tunables
# ----------------------------------------------------------------------------
TIME_BUDGET = 0.22      # seconds of Monte-Carlo per decision (hard cap on sims below)
MAX_SIMS = 1500

RANKS = {name: i for i, name in enumerate('one two three four five six seven eight nine ten jack queen king ace'.split(), 1)}
SUITS = ['club', 'diamond', 'heart', 'spade']


def parseCard(card):
    return (RANKS[str(card.rank.value).lower()], str(card.suit.value).lower())


# ----------------------------------------------------------------------------
# Hand evaluation (works for 3..7 cards; higher tuple == better hand)
# ----------------------------------------------------------------------------
def straightHigh(ranks):
    ranks = set(ranks) | ({1} if 14 in ranks else set())
    return next((high for high in range(14, 4, -1) if all(high - k in ranks for k in range(5))), 0)


def evaluateHand(cards):
    counts = {}
    for rank, suit in cards:
        counts[rank] = counts.get(rank, 0) + 1
    groups = sorted(counts, key=lambda rank: (counts[rank], rank), reverse=True)
    flush = None
    for suit in SUITS:
        suited = sorted((rank for rank, s in cards if s == suit), reverse=True)
        if len(suited) >= 5:
            flush = suited
            if straightHigh(suited):
                return (8, straightHigh(suited))
    top = counts[groups[0]]
    second = counts[groups[1]] if len(groups) > 1 else 0
    if top == 4:
        return (7, groups[0], max(groups[1:], default=0))
    if top == 3 and second >= 2:
        return (6, groups[0], groups[1])
    if flush:
        return (5,) + tuple(flush[:5])
    sh = straightHigh(groups)
    if sh:
        return (4, sh)
    if top == 3:
        return (3, groups[0]) + tuple(sorted(groups[1:], reverse=True)[:2])
    if top == 2 and second == 2:
        return (2, groups[0], groups[1], max(groups[2:], default=0))
    if top == 2:
        return (1, groups[0]) + tuple(sorted(groups[1:], reverse=True)[:3])
    return (0,) + tuple(sorted(groups, reverse=True)[:5])


# ----------------------------------------------------------------------------
# Preflop hand strength (Chen formula) and precomputed range pools
# ----------------------------------------------------------------------------
def chenScore(card1, card2):
    value = lambda rank: {14: 10, 13: 8, 12: 7, 11: 6}.get(rank, rank / 2.0)
    hi, lo = max(card1[0], card2[0]), min(card1[0], card2[0])
    if hi == lo:
        return max(5.0, 2 * value(hi))
    gap = hi - lo - 1
    score = value(hi) + (2 if card1[1] == card2[1] else 0) - {0: 0, 1: 1, 2: 2, 3: 4}.get(gap, 5)
    if gap <= 1 and hi < 12:
        score += 1
    return float(-(-score // 1))  # ceil


CARDS = [(r, s) for r in range(2, 15) for s in SUITS]
COMBOS = list(combinations(CARDS, 2))
CHEN = {c: chenScore(c[0], c[1]) for c in COMBOS}
_poolCache = {}


def chenPool(thr):
    if thr not in _poolCache:
        _poolCache[thr] = [c for c in COMBOS if CHEN[c] >= thr]
    return _poolCache[thr]


# ----------------------------------------------------------------------------
# Monte-Carlo equity against explicit opponent ranges
# ----------------------------------------------------------------------------
def simulate(hand, board, pools, budget=TIME_BUDGET, minSims=120, maxSims=MAX_SIMS):
    """Equity of `hand` vs one opponent per entry of `pools` (each a list of 2-card combos)."""
    hand = list(hand)
    board = list(board)
    known = set(hand) | set(board)
    rest = [c for c in CARDS if c not in known]
    need = 5 - len(board)
    pools = [p if p else COMBOS for p in pools]
    randrange = random.randrange
    nRest = len(rest)
    score = 0.0
    sims = 0
    start = time.perf_counter()
    while sims < maxSims:
        if sims >= minSims and (sims & 31) == 0 and time.perf_counter() - start > budget:
            break
        sims += 1
        used = set(known)
        opps = []
        for pool in pools:
            h = None
            for _ in range(25):
                cand = pool[randrange(len(pool))]
                if cand[0] not in used and cand[1] not in used:
                    h = cand
                    break
            if h is None:
                while True:
                    a, b = rest[randrange(nRest)], rest[randrange(nRest)]
                    if a != b and a not in used and b not in used:
                        h = (a, b)
                        break
            used.add(h[0])
            used.add(h[1])
            opps.append(h)
        runout = []
        while len(runout) < need:
            c = rest[randrange(nRest)]
            if c not in used:
                used.add(c)
                runout.append(c)
        full = board + runout
        mine = evaluateHand(hand + full)
        best = None
        ties = 0
        lost = False
        for h in opps:
            sc = evaluateHand([h[0], h[1]] + full)
            if sc > mine:
                lost = True
                break
            if sc == mine:
                ties += 1
        if lost:
            continue
        score += 1.0 / (1 + ties)
    return score / sims


def shoveEV(hand, others, pot, myAdd, myTotal, bigBlind, numSims):
    """EV (relative to folding) of shoving, assuming opponents call with Chen-range based on pot odds."""
    hand = list(hand)
    known = set(hand)
    rest = [c for c in CARDS if c not in known]
    info = []
    for p in others:
        total = p.chips_in_stack + p.chips_bet
        put = max(0, min(total, myTotal) - p.chips_bet)
        if p.chips_in_stack <= 0:
            continue
        req = put / (pot + myAdd + put) if (pot + myAdd + put) > 0 else 0.5
        thr = 1 if req < 0.25 else 3 if req < 0.32 else 5 if req < 0.38 else 7 if req < 0.43 else 9
        if total / bigBlind < 10:
            thr = 1
        pool = chenPool(thr)
        info.append((len(pool) / float(len(COMBOS)), pool, put))
    total_ev = 0.0
    for _ in range(numSims):
        used = set(known)
        callers = []
        bets = 0
        for pc, pool, put in info:
            if random.random() < pc:
                for _t in range(25):
                    cand = pool[random.randrange(len(pool))]
                    if cand[0] not in used and cand[1] not in used:
                        used.add(cand[0])
                        used.add(cand[1])
                        callers.append(cand)
                        bets += put
                        break
        if not callers:
            total_ev += pot
            continue
        runout = random.sample([c for c in rest if c not in used], 5)
        mine = evaluateHand(hand + runout)
        scores = [evaluateHand([c[0], c[1]] + runout) for c in callers]
        best = max(scores)
        if mine > best:
            total_ev += pot + bets
        elif mine == best:
            k = 1 + sum(1 for s in scores if s == mine)
            total_ev += (pot + bets + myAdd) / k - myAdd
        else:
            total_ev -= myAdd
    return total_ev / numSims


# ----------------------------------------------------------------------------
# Postflop opponent range narrowing
# ----------------------------------------------------------------------------
def postflopTiers(hand, board):
    """Return {0..3: pool}; tier 0 = any hand, tier 3 = shows big strength (value-heavy)."""
    known = set(hand) | set(board)
    rest = [c for c in CARDS if c not in known]
    bscore = evaluateHand(board)
    bc = bscore[0]
    bmax = max(r for r, _ in board)
    river = len(board) == 5
    lv = [[], [], [], []]
    for a, b in combinations(rest, 2):
        sc = evaluateHand([a, b] + board)
        cat = sc[0]
        if cat > bc:
            level = 3 if cat >= 2 else (2 if sc[1] >= bmax else 1)
        elif cat == bc and cat >= 4 and sc > bscore:
            level = 3
        else:
            level = 0
        lv[level].append((a, b))

    def sub(lst, p):
        return [x for x in lst if random.random() < p]

    allc = lv[0] + lv[1] + lv[2] + lv[3]
    t1 = lv[1] + lv[2] + lv[3] + sub(lv[0], 0.3 if river else 0.5)
    t2 = lv[2] + lv[3] + sub(lv[0] + lv[1], 0.08 if river else 0.2)
    t3 = lv[3] + sub(lv[2], 0.5) + sub(lv[0] + lv[1], 0.02 if river else 0.06)
    return {0: allc or COMBOS, 1: t1 or allc, 2: t2 or t1 or allc, 3: t3 or t2 or allc}


def raiserThr(level, theirBBs):
    if theirBBs <= 12:
        return 4
    if level <= 2.5:
        return 5
    if level <= 4.5:
        return 7
    if level <= 9:
        return 9
    if level <= 20:
        return 10
    return 11


def openThr(nLive):
    if nLive >= 7:
        return 9
    if nLive >= 5:
        return 8
    if nLive >= 4:
        return 7
    if nLive == 3:
        return 6
    if nLive == 2:
        return 4
    return 3


# ----------------------------------------------------------------------------
# Main decision
# ----------------------------------------------------------------------------
def decide(state):
    me = state.my_player
    stack = me.chips_in_stack
    if stack <= 0:
        return Action.check()
    bigBlind = max(state.big_blind, 1)
    hand = [parseCard(c) for c in me.hole_cards]
    board = [parseCard(c) for c in state.community_cards]
    pot = max(int(state.chips_in_pot), 0)
    maxBet = max(p.chips_bet for p in state.players)
    toCall = max(0, maxBet - me.chips_bet)
    leftAfterCalling = stack - toCall
    others = [p for p in state.players if p is not me and not p.has_folded]
    canBeCalled = any(p.chips_in_stack > 0 for p in others)
    myTotal = stack + me.chips_bet
    bbs = myTotal / bigBlind

    levels = sorted(set(p.chips_bet for p in state.players), reverse=True)
    lastRaise = (levels[0] - levels[1]) if len(levels) > 1 else levels[0]
    minRaise = max(bigBlind, lastRaise)

    def passive():
        return Action.check() if toCall == 0 else Action.call()

    def foldOrCheck():
        return Action.check() if toCall == 0 else Action.fold()

    def shove():
        if leftAfterCalling <= 0 or not canBeCalled:
            return passive()
        return Action.raise_by(int(leftAfterCalling))

    def raiseBy(amount):
        if leftAfterCalling <= 0 or not canBeCalled:
            return passive()
        amt = int(max(amount, minRaise))
        if amt >= leftAfterCalling or (leftAfterCalling - amt) <= 0.5 * (toCall + amt):
            return Action.raise_by(int(leftAfterCalling))
        return Action.raise_by(amt)

    def raiseTo(total):
        return raiseBy(total - maxBet)

    if not others:
        return passive()

    # ------------------------------------------------------------------ preflop
    if not board:
        chen = chenScore(hand[0], hand[1])
        raised = maxBet > bigBlind
        nLive = len(others)

        if not raised:
            dead = pot - 1.5 * bigBlind
            limpers = max(0, min(6, int(round(dead / bigBlind)))) if dead > 0 else 0
            if bbs <= 10:
                if toCall == 0 and chen < 10:
                    return Action.check()
                if canBeCalled and shoveEV(hand, others, pot, stack, myTotal, bigBlind, 300) > 0:
                    return shove()
                return foldOrCheck()
            thr = openThr(nLive) - (1 if limpers else 0)
            if chen >= thr:
                return raiseTo((3 + limpers) * bigBlind)
            if toCall == 0:
                return Action.check()
            if toCall <= bigBlind and chen >= max(5, openThr(nLive) - 2):
                return Action.call()
            return Action.fold()

        # facing a raise
        if toCall == 0:
            return Action.check()
        level = maxBet / float(bigBlind)
        pools = []
        raiserDone = False
        waiting = 0
        for p in others:
            theirBBs = (p.chips_in_stack + p.chips_bet) / float(bigBlind)
            if p.chips_bet >= maxBet:
                rthr = raiserThr(level, theirBBs)
                if raiserDone:
                    rthr = max(3, rthr - 2)
                raiserDone = True
                pools.append(chenPool(rthr))
            elif p.chips_bet > bigBlind:
                pools.append(chenPool(max(3, raiserThr(level, theirBBs) - 2)))
            elif p.chips_in_stack > 0:
                waiting += 1
        if not pools:
            pools = [chenPool(7)]
        eq = simulate(hand, board, pools)
        n = len(pools)
        fair = 1.0 / (n + 1)
        strength = (eq - fair) / (1.0 - fair)
        req = toCall / float(pot + toCall)
        squeeze = 0.01 * min(waiting, 5)
        margin = 0.03 + squeeze + (0.03 if toCall > 0.3 * stack else 0.0)

        if bbs <= 10:
            if eq > req + 0.01 + squeeze:
                return shove() if eq >= 0.55 else passive()
            return Action.fold()
        if strength >= 0.28 and eq >= req + 0.10:
            return raiseTo(3 * maxBet + (n - 1) * bigBlind)
        if eq >= req + margin:
            return passive()
        return Action.fold()

    # ----------------------------------------------------------------- postflop
    river = len(board) == 5
    if toCall > 0:
        tiers = postflopTiers(hand, board)
        frac = toCall / float(max(pot - toCall, 1))
        tier = 1 if frac < 0.34 else 2 if frac < 0.85 else 3
        pools = []
        for p in others:
            if p.chips_bet >= maxBet:
                t = max(tier, 2) if p.chips_in_stack <= 0 else tier
            elif p.chips_bet > 0:
                t = 1
            else:
                t = 0
            pools.append(tiers[t])
    else:
        pools = [COMBOS] * len(others)

    eq = simulate(hand, board, pools)
    n = len(pools)
    fair = 1.0 / (n + 1)
    strength = (eq - fair) / (1.0 - fair)

    if toCall == 0:
        if not canBeCalled:
            return Action.check()
        spr = leftAfterCalling / float(max(pot, 1))
        if spr <= 1.2 and strength >= 0.35:
            return shove()
        for minStrength, fraction in [(0.70, 0.80), (0.50, 0.60), (0.30, 0.40)]:
            if strength >= minStrength:
                return raiseBy(pot * fraction)
        return Action.check()

    req = toCall / float(pot + toCall)
    if leftAfterCalling <= 0:
        return Action.call() if eq > req + 0.01 else Action.fold()
    if strength >= 0.60 and eq >= req + 0.12 and canBeCalled:
        return raiseBy(pot * 0.75)
    margin = 0.03 + (0.03 if toCall > 0.5 * stack else 0.0)
    if eq >= req + margin:
        return Action.call()
    if toCall <= 0.05 * pot and eq >= req:
        return Action.call()
    return Action.fold()


def myAI(state: GameState) -> Action:
    try:
        return decide(state)
    except Exception:
        me = state.my_player
        toCall = max(player.chips_bet for player in state.players) - me.chips_bet
        return Action.check() if toCall <= 0 else Action.fold()


def defaultAI(state: GameState) -> Action: # This ai runs if myAI raises an exception, returns an invalid action or takes too long
    return Action.check() if not state.my_player.chips_in_stack or state.my_player.chips_bet == max(player.chips_bet for player in state.players) else Action.fold()


