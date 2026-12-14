"""Units and delivery descriptions shared by the fitted and proposed task chains."""


def ms(us):
    if us < 0:
        return "-" + ms(-us)
    whole, part = divmod(us, 1000)
    return f"{whole:,}." + f"{part:03}".rstrip("0") if part else f"{whole:,}"


def span(pair):
    return "–".join(ms(v) for v in dict.fromkeys(pair))


def policy(stage):
    delivery = stage["delivery"]
    kind = delivery["kind"]
    if kind == "fifo":
        overflow = "evict oldest" if delivery["overflow"] == "drop_oldest" else "reject newest"
        return f'FIFO {delivery["capacity"]}, {overflow}'
    if kind == "loss":
        return f'periodic loss every {delivery["every"]} writes, offset {delivery["offset"]} (zero-based)'
    if kind == "lag":
        return f'lag by {delivery["writes"]} write' + ("s" if delivery["writes"] != 1 else "")
    return "latest value"
