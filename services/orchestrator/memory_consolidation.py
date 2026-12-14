# memory_consolidation.py
# Phase 6: Cognitive Multi-Agent Architecture

import json
import time

try:
    from langchain.prompts import PromptTemplate
    from langchain_core.output_parsers import JsonOutputParser
    from langchain_core.pydantic_v1 import BaseModel, Field
    HAS_LLM = True
    
    class MemoryWisdom(BaseModel):
        generalized_learnings: list[str] = Field(description="List of generalized learnings extracted from the logs.")
        high_risk_zones: list[str] = Field(description="List of dangerous or high risk locations identified from the logs.")
except ImportError:
    HAS_LLM = False

# Feature 80: Episodic Memory Consolidation
def consolidate_daily_memories(raw_memory_logs: list) -> dict:
    """
    Compresses massive daily threat logs into high-level 'wisdom' overnight.
    Allows the AI to learn from the day's walks and generalize safety profiles.
    """
    print("[MEMORY CONSOLIDATION] Initiating overnight learning sequence...")
    
    if not raw_memory_logs:
        print("[MEMORY CONSOLIDATION] No logs to consolidate.")
        return {"generalized_learnings": [], "high_risk_zones": []}
    
    if HAS_LLM:
        try:
            # We initialize via the factory which falls back to Ollama if needed
            from llm_factory import get_llm
            llm = get_llm(temperature=0.2)
            
            parser = JsonOutputParser(pydantic_object=MemoryWisdom)
            
            # Formulate the prompt
            prompt = PromptTemplate(
                template="""Analyze the following spatial and threat logs for a blind user's daily navigation.
Identify any recurring obstacles, patterns, or dangerous zones.
Extract this into 'generalized_learnings' and 'high_risk_zones'.

{format_instructions}

Logs:
{logs}""",
                input_variables=["logs"],
                partial_variables={"format_instructions": parser.get_format_instructions()},
            )
            
            chain = prompt | llm | parser
            
            print("[MEMORY CONSOLIDATION] Sending logs to LLM for deep analysis...")
            # Execute actual LLM invocation
            wisdom = chain.invoke({"logs": json.dumps(raw_memory_logs)})
            
            print("[MEMORY CONSOLIDATION] Success. Generated 'Wisdom':")
            print(json.dumps(wisdom, indent=2))
            return wisdom
            
        except Exception as e:
            # Deep-scan fix: this used to also set the module-global HAS_LLM = False, which
            # doesn't mean what it looks like it means. HAS_LLM should record one fact — did the
            # langchain import succeed — not "did the most recent LLM call happen to succeed".
            # consolidate_daily_memories runs once as an overnight batch job; a single transient
            # failure here (Ollama momentarily unreachable, one malformed JSON response) used to
            # permanently flip the shared flag for the rest of the process's uptime — silently
            # downgrading post_trip_spatial_debriefing too, a completely different feature that
            # checks the same global, with no relationship to why consolidation failed once. Each
            # call now degrades to its own fallback for that call only and is free to try the LLM
            # again next time, exactly like every other optional-LLM call site elsewhere in this
            # codebase (routing.py, rag.py) already does.
            print(f"[MEMORY CONSOLIDATION] LLM execution failed, falling back to heuristics: {e}")

    # Fallback if LLM fails or is not available
    wisdom = {
        "generalized_learnings": [],
        "high_risk_zones": []
    }
    if len(raw_memory_logs) > 5:
        wisdom["generalized_learnings"].append("User struggles with uneven pavement. Increase tactile warning buffer by 0.5 meters.")
        wisdom["high_risk_zones"].append("Unknown area with frequent erratic traffic.")
        
    print("[MEMORY CONSOLIDATION] Success (Heuristics). Generated 'Wisdom':")
    print(json.dumps(wisdom, indent=2))
    return wisdom

def post_trip_spatial_debriefing(trip_logs: list) -> str:
    """
    Feature 114: Post-Trip Spatial Debriefing.
    Reconstructs the journey at home to build a mental map for the user.
    """
    if not trip_logs:
        return "No recent trip data to debrief."
        
    global HAS_LLM
    if HAS_LLM:
        try:
            from llm_factory import get_llm
            llm = get_llm(temperature=0.5)
            prompt = PromptTemplate.from_template(
                """You are a helpful and reassuring AI guide for a visually impaired user.
The user has just completed a trip. Based on the following trip logs, provide a warm, 
conversational, and brief spatial debriefing (2-3 sentences max) to help them build a mental map 
of the landmarks they passed and how well they navigated. Do not list raw timestamps.

Trip Logs:
{logs}"""
            )
            chain = prompt | llm
            print("[MEMORY DEBRIEF] Generating natural language debriefing...")
            response = chain.invoke({"logs": json.dumps(trip_logs)})
            return response.content
        except Exception as e:
            print(f"[MEMORY DEBRIEF] LLM failed, using fallback: {e}")
            
    # Fallback logic
    landmarks = set()
    for log in trip_logs:
        if isinstance(log, dict) and "tags" in log:
            for item in log.get("tags", []):
                if item.lower() in ["park", "bakery", "intersection", "bus stop", "construction", "pharmacy"]:
                    landmarks.add(item.lower())
                
    if landmarks:
        landmark_str = ", ".join(landmarks)
        return f"Trip Debrief: Today you successfully navigated past: {landmark_str}. Your mental map has been updated."
        
    return "Trip Debrief: A quiet trip with no major new landmarks."

def prune_semantic_memory(rag_db: list) -> list:
    """
    Feature 81: Semantic Memory Pruning
    Collapses redundant RAG events into overarching behavioral rules to prevent memory bloat.
    """
    print("[MEMORY CONSOLIDATION] Pruning redundant semantic memories...")
    
    # In a real vector DB, we'd cluster embeddings and merge.
    # Here we mock it by deduplicating similar string patterns.
    unique_memories = []
    seen_patterns = set()
    
    for memory in rag_db:
        if isinstance(memory, dict) and "event" in memory:
            # Simple heuristic: Group by the first 3 words (e.g. "Autorickshaw swerved close")
            pattern = " ".join(memory["event"].split()[:3]).lower()
            if pattern not in seen_patterns:
                seen_patterns.add(pattern)
                unique_memories.append(memory)
        elif isinstance(memory, str):
            pattern = " ".join(memory.split()[:3]).lower()
            if pattern not in seen_patterns:
                seen_patterns.add(pattern)
                unique_memories.append(memory)
                
    pruned_count = len(rag_db) - len(unique_memories)
    print(f"[MEMORY CONSOLIDATION] Pruned {pruned_count} redundant memories.")
    return unique_memories

if __name__ == "__main__":
    mock_logs = [
        "10:00 AM - Rapidly moving autorickshaw near Main St.",
        "10:05 AM - Uneven pavement detected.",
        "05:00 PM - High-speed autorickshaw near Main St.",
        "05:12 PM - Sudden noise, potential threat on Main St.",
        "06:00 PM - Autorickshaw swerved close to user on Main St."
    ]
    # For trip debrief test, we need structured tags
    trip_mock_logs = [
        {"time": "10:00", "tags": ["bakery", "pedestrians"]},
        {"time": "10:15", "tags": ["intersection", "traffic"]},
        {"time": "10:30", "tags": ["park", "dog"]}
    ]
    
    print("\n--- Testing Episodic Memory Consolidation ---")
    consolidate_daily_memories(mock_logs)
    
    print("\n--- Testing Post-Trip Debriefing ---")
    print(post_trip_spatial_debriefing(trip_mock_logs))
