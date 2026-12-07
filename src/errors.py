"""Exceptions shared by the bot, calculator and fuzzy-matching modules.
"""


class EntityNotFoundError(Exception):
    def __init__(
        self,
        name,
        message="The requested entity was not found. Please try again.",
    ):
        self.name = name
        self.message = message
        super().__init__(self.message)

    def show_message(self):
        return self.message


class InvalidTypeError(EntityNotFoundError):
    def __init__(
        self,
        name,
        message="The entity was invalid for this operation. Please try again.",
    ):
        super().__init__(name, message)


class TargetNotFoundError(EntityNotFoundError):
    def __init__(
        self,
        name,
        message=f"The detected target is not found in my data set. Please try again.",
    ):
        super().__init__(name, message)


class TargetOfTypeNotFoundError(EntityNotFoundError):
    def __init__(
        self,
        name,
        message=f"The detected target for this operation is not found in my data set. Please try again.",
    ):
        super().__init__(name, message)


class WeaponNotFoundError(EntityNotFoundError):
    def __init__(
        self,
        name,
        message=f"The detected weapon is not found in my data set. Please try again.",
    ):
        super().__init__(name, message)


class LocationNotFoundError(EntityNotFoundError):
    def __init__(
        self,
        name,
        message="I could not process a request because the town/relic was not found. Please try again.",
    ):
        super().__init__(name, message)


class BunkerSpecParseError(TargetNotFoundError):
    def __init__(
        self,
        name,
        message="Invalid bunker specification, please try again with this example format: \n`how many <weapon> to kill size <number> tier <1/2/3> bunker with <numer> <modification> ...`\nEx: `How many tremola to kill a size 15 t3 bunker with 2 mg 3 atg 3 howi 1 ramp`",
    ):
        super().__init__(name, message)
