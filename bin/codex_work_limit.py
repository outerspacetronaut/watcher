"""Event-driven work-item interruption for the restricted fixture builder.

This is not a Claude turn/dollar conversion or pre-admission tool fence. A native
item may already be executing when its event arrives. The parent interrupts the
owned builder group at the observed boundary; finite elapsed/IO bounds also hold.
"""


class WorkLimit(ValueError):
    pass


class WorkBudget:
    def __init__(self, maximum):
        if type(maximum) is not int or not 1 <= maximum <= 4096:
            raise ValueError('work-item limit must be between1 and4096')
        self.maximum = maximum
        self.items = {}

    def observe(self, event):
        if event.get('type') not in ('item.started', 'item.updated', 'item.completed'):
            return
        item = event.get('item')
        if type(item) is not dict or type(item.get('type')) is not str:
            raise ValueError('work-item event lacks a type')
        # Messages/reasoning are bounded by the existing event/transcript deadline
        # and size controls. Every other native item counts, including new tools.
        if item['type'] in ('agent_message', 'reasoning'):
            return
        ident = item.get('id')
        if type(ident) is not str or not 1 <= len(ident) <= 256 or '\0' in ident:
            raise ValueError('work-item event lacks bounded identity')
        if ident in self.items:
            if self.items[ident] != item['type']:
                raise ValueError('work-item identity changed type')
            return
        self.items[ident] = item['type']
        if len(self.items) >= self.maximum:
            raise WorkLimit('observed work-item ceiling reached (%s)' % self.maximum)
