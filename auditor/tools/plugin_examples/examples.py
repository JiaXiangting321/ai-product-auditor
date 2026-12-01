"""External plugin contract examples used only by local acceptance."""
import time

def result(plugin,version,context,**metrics):
    return dict(plugin_id=plugin,plugin_version=version,input_schema_version=context["schema_version"],
                metrics=metrics,diagnostics=[],errors=[])

def evaluate(inputs,outputs,references,context):
    return result("local-fixture","2.1",context,tasks=len(inputs),predictions=len(outputs),references=len(references))

def failure(inputs,outputs,references,context):
    raise ValueError("Synthetic plugin failure")

def slow(inputs,outputs,references,context):
    time.sleep(6)
    return result("fixture-timeout","1.0",context)

def mutation(inputs,outputs,references,context):
    if inputs:
        inputs[0]["metadata"]["plugin_probe"]=True
    outputs.clear()
    references.clear()
    return result("fixture-mutation","1.0",context)
