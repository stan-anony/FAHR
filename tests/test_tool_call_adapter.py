from langchain_core.messages import AIMessage

from harness_bank.uspto_student.tools.propose_retrosynthesis import propose_retrosynthesis
from harness_bank.uspto_student.tools.smiles_check import smiles_check
from harness_bank.uspto_student.tools.verify_answer import verify_answer
from fahr.tool_call_adapter import normalize_qwen_tool_call


def test_native_tool_call_is_preserved():
    message = AIMessage(
        content="",
        tool_calls=[{"name": "execute", "args": {"command": "pwd"}, "id": "x"}],
    )
    assert normalize_qwen_tool_call(message) is message


def test_qwen_xml_in_reasoning_becomes_execute_call():
    message = AIMessage(
        content="",
        additional_kwargs={
            "reasoning_content": (
                "Inspect the workbook.\n<tool_call>"
                "<function=execute><parameter=command>ls -l</parameter>"
                "</function></tool_call>"
            )
        },
    )
    normalized = normalize_qwen_tool_call(message)
    assert normalized.tool_calls[0]["args"] == {"command": "ls -l"}
    assert normalized.additional_kwargs["reasoning_content"] == "Inspect the workbook."


def test_qwen_xml_in_visible_content_is_cleaned():
    message = AIMessage(
        content="<tool_call><function=execute><parameter=command>echo hi</parameter>"
        "</function></tool_call>"
    )
    normalized = normalize_qwen_tool_call(message)
    assert normalized.content == ""
    assert normalized.tool_calls[0]["args"]["command"] == "echo hi"


def test_malformed_xml_is_not_guessed():
    message = AIMessage(
        content="<tool_call><function=execute><parameter=command>echo hi</function>"
    )
    assert normalize_qwen_tool_call(message) is message


def test_separate_reasoning_does_not_hide_visible_tool_call():
    message = AIMessage(
        content="<tool_call><function=execute><parameter=command>ls</parameter></function></tool_call>",
        additional_kwargs={"reasoning_content": "Inspect the files."},
        usage_metadata={"input_tokens": 3, "output_tokens": 4, "total_tokens": 7},
    )
    result = normalize_qwen_tool_call(message)
    assert result.tool_calls[0]["args"]["command"] == "ls"
    assert result.additional_kwargs["reasoning_content"] == "Inspect the files."
    assert result.content == ""
    assert result.usage_metadata == message.usage_metadata


def test_multiple_xml_calls_are_not_silently_reduced_to_one():
    call = "<tool_call><function=execute><parameter=command>ls</parameter></function></tool_call>"
    message = AIMessage(content=call + call)
    assert normalize_qwen_tool_call(message) is message


def test_hstar_xml_tool_call_uses_enabled_tool_schema():
    tools = {
        tool.name: tool
        for tool in (propose_retrosynthesis, smiles_check, verify_answer)
    }
    xml = (
        '<tool_call><function=propose_retrosynthesis>'
        '<parameter=product_smiles>CCO</parameter>'
        '<parameter=reaction_type>Reduction</parameter>'
        '</function></tool_call>'
    )
    message = AIMessage(content=xml)
    assert normalize_qwen_tool_call(message) is message
    converted = normalize_qwen_tool_call(message, allowed_tools=tools)
    assert converted.content == ""
    assert converted.tool_calls[0]["name"] == "propose_retrosynthesis"
    assert converted.tool_calls[0]["args"] == {
        "product_smiles": "CCO", "reaction_type": "Reduction"
    }
    assert converted.tool_calls[0]["id"]


def test_hstar_xml_from_uspto_rollout_is_executed():
    tools = {propose_retrosynthesis.name: propose_retrosynthesis}
    message = AIMessage(content=(
        "<tool_call>\n<function=propose_retrosynthesis>\n"
        "<parameter=product_smiles>\nNc1ccc(-c2nc3ccncc3o2)s1\n</parameter>\n"
        "<parameter=reaction_type>\nReductions\n</parameter>\n"
        "</function>\n</tool_call>"
    ))
    converted = normalize_qwen_tool_call(message, allowed_tools=tools)
    assert converted.content == ""
    assert converted.tool_calls[0]["name"] == "propose_retrosynthesis"
    assert converted.tool_calls[0]["args"] == {
        "product_smiles": "Nc1ccc(-c2nc3ccncc3o2)s1",
        "reaction_type": "Reductions",
    }


def test_hstar_xml_empty_optional_parameter_uses_default():
    tools = {propose_retrosynthesis.name: propose_retrosynthesis}
    message = AIMessage(content=(
        "<tool_call><function=propose_retrosynthesis>"
        "<parameter=product_smiles>CCO</parameter>"
        "<parameter=reaction_type>\n\n</parameter>"
        "</function></tool_call>"
    ))
    converted = normalize_qwen_tool_call(message, allowed_tools=tools)
    assert converted.tool_calls[0]["args"] == {"product_smiles": "CCO"}


def test_hstar_xml_list_and_default_arguments_are_validated():
    tools = {tool.name: tool for tool in (smiles_check, verify_answer)}
    smiles = AIMessage(content=(
        '<tool_call><function=smiles_check>'
        '<parameter=product>CCO</parameter>'
        '<parameter=candidate_sets>[["CC", "O"], ["CO"]]</parameter>'
        '</function></tool_call>'
    ))
    converted = normalize_qwen_tool_call(smiles, allowed_tools=tools)
    assert converted.tool_calls[0]["args"]["candidate_sets"] == [["CC", "O"], ["CO"]]
    verify = AIMessage(content=(
        '<tool_call><function=verify_answer>'
        '<parameter=path>/app/answer.txt</parameter>'
        '<parameter=rewrite_canonical>false</parameter>'
        '</function></tool_call>'
    ))
    assert normalize_qwen_tool_call(verify, allowed_tools=tools).tool_calls[0]["args"] == {
        "path": "/app/answer.txt", "rewrite_canonical": False
    }


def test_hstar_xml_unsafe_or_ambiguous_calls_are_not_executed():
    tools = {tool.name: tool for tool in (propose_retrosynthesis, smiles_check)}
    template = '<tool_call><function=propose_retrosynthesis>{}</function></tool_call>'
    samples = (
        template.format('<parameter=reaction_type>Reduction</parameter>'),
        template.format('<parameter=product_smiles>CCO</parameter>'
                        '<parameter=unexpected>foo</parameter>'),
        template.format('<parameter=product_smiles>CCO</parameter>'
                        '<parameter=product_smiles>CCC</parameter>'),
        template.format('<parameter=product_smiles></parameter>'),
        '<tool_call><function=absent><parameter=x>y</parameter></function></tool_call>',
        '<tool_call><function=smiles_check><parameter=product>CCO</parameter>'
        '<parameter=candidate_sets>not a list</parameter></function></tool_call>',
        template.format('<parameter=product_smiles>CCO</parameter>') * 2,
    )
    for xml in samples:
        message = AIMessage(content=xml)
        assert normalize_qwen_tool_call(message, allowed_tools=tools) is message


def test_native_hstar_call_is_preserved():
    message = AIMessage(content="", tool_calls=[{
        "name": "verify_answer", "args": {"path": "/app/answer.txt"}, "id": "native"
    }])
    assert normalize_qwen_tool_call(
        message, allowed_tools={"verify_answer": verify_answer}
    ) is message
