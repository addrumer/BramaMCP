import argparse
import ast
import operator
from mcp.server.mcpserver import MCPServer

# Mock serwera matematycznego MCP komunikujący się za pośrednictwem transportu SSE
mcp = MCPServer("Math Server")

# Bezpieczny ewaluator wyrażeń matematycznych oparty o drzewo AST.
# Zamiast niebezpiecznego eval(), parsujemy drzewo składniowe i dopuszczamy
# wyłącznie zdefiniowane, bezpieczne operatory arytmetyczne.
def eval_expr(expr):
    """Bezpiecznie oblicza wartość prostego wyrażenia matematycznego."""
    ops = {
        ast.Add: operator.add, ast.Sub: operator.sub, 
        ast.Mult: operator.mul, ast.Div: operator.truediv, 
        ast.Pow: operator.pow, ast.BitXor: operator.xor,
        ast.USub: operator.neg
    }
    
    def eval_(node):
        if isinstance(node, ast.Constant): # Stałe liczbowe (Python 3.8+)
            return node.value
        elif isinstance(node, ast.BinOp):
            return ops[type(node.op)](eval_(node.left), eval_(node.right))
        elif isinstance(node, ast.UnaryOp):
            return ops[type(node.op)](eval_(node.operand))
        else:
            raise TypeError(f"Niedozwolony element składni: {type(node).__name__}")
            
    return eval_(ast.parse(expr, mode='eval').body)

@mcp.tool()
def calculate(expression: str) -> str:
    """Oblicza wynik prostego wyrażenia matematycznego."""
    try:
        result = eval_expr(expression)
        return str(result)
    except Exception as e:
        return f"Error: {e}"

if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8002, help="Port serwera SSE")
    args = parser.parse_args()
    
    mcp.run(transport="sse", host="0.0.0.0", port=args.port)
