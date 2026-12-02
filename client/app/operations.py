"""Чистая логика управления длительными операциями интерфейса."""
from dataclasses import dataclass


@dataclass(frozen=True)
class Ticket:
    number: int
    generation: int
    exclusive: bool


class Operations:
    def __init__(self):
        self.generation = 0
        self.next_number = 0
        self.exclusive = None
        self.closed = False
        self.active = set()

    def begin(self, exclusive=False):
        if self.closed or self.exclusive is not None:
            return None
        # Начало изменяющего действия делает ранее запущенные чтения устаревшими.
        if exclusive:
            self.generation += 1
        self.next_number += 1
        ticket = Ticket(self.next_number, self.generation, exclusive)
        self.active.add(ticket.number)
        if exclusive:
            self.exclusive = ticket
        return ticket

    def navigate(self):
        if self.closed or self.exclusive is not None:
            return False
        self.generation += 1
        return True

    def close(self):
        if self.exclusive is not None:
            return False
        self.closed = True
        self.generation += 1
        return True

    def complete(self, ticket):
        if ticket.number not in self.active:
            return False
        self.active.remove(ticket.number)
        if self.exclusive == ticket:
            self.exclusive = None
        return not self.closed and self.generation == ticket.generation
