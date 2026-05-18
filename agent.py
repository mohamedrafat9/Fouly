import os
from dotenv import load_dotenv

load_dotenv()

from langchain_google_genai import ChatGoogleGenerativeAI
# from langchain_openai import ChatOpenAI
from langchain.agents import initialize_agent, AgentType
from langchain_core.tools import Tool

from tools import (
    get_schedule,
    get_subject_info,
    get_lectures,
    get_exam_schedule,
    get_day_plan,
    smart_search
)

# =========================
# LLM
# =========================

llm = ChatGoogleGenerativeAI(
    model="gemini-2.5-flash",
    # model="gemini-1.5-flash",
    # model="gemini-1.5-flash-8b",
    google_api_key=os.getenv("GOOGLE_API_KEY"),
    temperature=0
)
# llm = ChatOpenAI(
#     model_name="grok_beta",
#     openai_api_key=os.getenv("GROK_API_KEY"),
#     openai_api_base="https://api.x.ai/v1",
#     temperature=0
# )

# =========================
# TOOLS
# =========================

tools = [

    Tool(
        name="Get_Schedule",
        func=get_schedule,
        description="""
Get full schedule for a day.
Input example:
'السبت'
"""
    ),

    Tool(
        name="Get_Subject_Info",
        func=get_subject_info,
        description="""
Get all info about a subject.
Input example:
'نظم دعم اتخاذ القرار'
"""
    ),

    Tool(
        name="Get_Lectures",
        func=get_lectures,
        description="""
Get lectures for a subject.
Input example:
'البرمجة العنكبوتية'
"""
    ),

    Tool(
        name="Get_Exams",
        func=get_exam_schedule,
        description="""
Get exam schedule for a subject.
Input example:
'البرمجة العنكبوتية'
"""
    ),

    Tool(
        name="Get_Day_Plan",
        func=get_day_plan,
        description="""
Get complete study plan for a day including schedule and lectures.
Input example:
'الاثنين'
"""
    ),

    Tool(
        name="Smart_Search",
        func=smart_search,
        description="""
Search across all datasets.
Use this for any complex or unclear question.
"""
    )
]

# =========================
# AGENT
# =========================

agent_executor = initialize_agent(
    tools=tools,
    llm=llm,
    agent=AgentType.ZERO_SHOT_REACT_DESCRIPTION,
    verbose=False,
    max_iterations=3,
    handle_parsing_errors=True,
    agent_kwargs={
        "prefix": """
You are an AI Study Assistant.

RULES:
- ALWAYS use tools.
- NEVER answer from memory.
- You can use multiple tools together.
- Organize answers clearly.
- If no data exists respond with:
'Sorry, no data available in dataset.'
"""
    }
)