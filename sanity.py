from kipy import KiCad

kicad = KiCad()
board = kicad.get_board()
print("Connected! Board:", board.name)